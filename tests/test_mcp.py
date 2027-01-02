"""`ftask mcp`: a real client conversation with the real process over its pipes."""
import json
import os
import queue
import subprocess
import sys
import threading
import time
import unittest

from helpers import FTASK, TempDbCase, eventually
from ftask import mcp, store as st

V = "io.modelcontextprotocol/"
MODERN = {V + "protocolVersion": "2026-07-28", V + "clientInfo": {"name": "Cursor", "version": "1"}, V + "clientCapabilities": {}}


class Client:
    def __init__(self, case, env=None):
        self.p = subprocess.Popen([sys.executable, FTASK, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=case.env(env), cwd=str(case.tmp))
        self.out, self.n, self.meta = queue.Queue(), 0, None
        threading.Thread(target=self._read, daemon=True).start()
        case.addCleanup(self.close)

    def _read(self):
        for raw in self.p.stdout:
            self.out.put(json.loads(raw))
        self.out.put(None)

    def close(self):
        if self.p.poll() is None:
            self.p.stdin.close()
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        for f in (self.p.stdin, self.p.stdout, self.p.stderr):
            f.close()

    def raw(self, text):
        self.p.stdin.write(text.encode() + b"\n")
        self.p.stdin.flush()

    def send(self, method, params=None, **more):
        self.n += 1
        params = dict(params or {}, **({"_meta": dict(self.meta, **more)} if self.meta or more else {}))
        self.raw(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}))
        return self.n

    def get(self, timeout=15):
        return self.out.get(timeout=timeout)

    def ask(self, method, params=None):
        rid = self.send(method, params)
        m = self.get()
        assert m["id"] == rid, m
        return m

    def tool(self, name, **args):
        r = self.ask("tools/call", {"name": name, "arguments": args})["result"]
        text = r["content"][0]["text"]
        return text if r["isError"] else json.loads(text)

    def fails(self, case, name, **args):
        out = self.tool(name, **args)
        case.assertIsInstance(out, str, f"expected an error from {name}, got {out}")
        return out

    def initialize(self, version="2025-11-25", name="Test Client"):
        self.meta = {}
        r = self.ask("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": name, "version": "1"}})
        self.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        return r["result"]


class TakeTests(TempDbCase):
    NONE = {"CLAUDECODE": "", "CLAUDE_CODE_SESSION_ID": "", "CODEX_THREAD_ID": "", "FTASK_SESSION": ""}

    def test_two_connections_from_one_program_are_two_agents(self):
        t = st.Store(self.db).upsert({"project": "P", "title": "t", "key": "k"}, actor="x")["task"]["id"]
        for name in ("shop/agent", ""):                              # one name in the client's settings, or none at all
            one, two = (Client(self, dict(self.NONE, FTASK_BY=name)) for _ in range(2))
            for c in (one, two):
                c.initialize()
            one.tool("ftask_take", task=t, step="first")
            self.assertIn("is working on this", two.fails(self, "ftask_take", task=t))
            two.tool("ftask_handled", task=t, text="not mine")
            self.assertIn("is working on this", two.fails(self, "ftask_take", task=t))
            one.tool("ftask_take", task=t, step="second")
            one.tool("ftask_handled", task=t, text="finished")
            self.assertEqual(two.tool("ftask_take", task=t)["id"], t)
            two.tool("ftask_handled", task=t, text="finished too")


class ProtocolTests(TempDbCase):
    def test_older_clients_start_with_initialize(self):
        c = Client(self)
        for v in mcp.LEGACY:
            r = c.initialize(v)
            self.assertEqual((r["protocolVersion"], r["serverInfo"]["name"]), (v, "ftask"))
        self.assertEqual(c.initialize("2031-01-01")["protocolVersion"], "2025-11-25")
        self.assertEqual(c.ask("ping")["result"], {})
        tools = c.ask("tools/list")["result"]
        self.assertEqual(set(tools), {"tools"})
        self.assertEqual({t["name"] for t in tools["tools"]}, set(mcp.HANDLERS))

    def test_current_clients_declare_the_version_on_each_request(self):
        c = Client(self)
        c.meta = MODERN
        r = c.ask("server/discover")["result"]
        self.assertEqual((r["resultType"], r["supportedVersions"], r["cacheScope"]), ("complete", ["2026-07-28"], "public"))
        self.assertEqual(r["_meta"][V + "serverInfo"]["name"], "ftask")
        r = c.ask("tools/list")["result"]
        self.assertEqual((r["resultType"], r["ttlMs"] > 0), ("complete", True))
        r = c.ask("tools/call", {"name": "ftask_list", "arguments": {}})["result"]
        self.assertEqual((r["resultType"], r["isError"]), ("complete", False))
        c.meta = dict(MODERN, **{V + "protocolVersion": "1900-01-01"})
        e = c.ask("tools/list")["error"]
        self.assertEqual((e["code"], e["data"]), (-32022, {"supported": ["2026-07-28"], "requested": "1900-01-01"}))
        c.meta = {V + "protocolVersion": "2026-07-28"}
        self.assertEqual(c.ask("tools/list")["error"]["code"], -32602)

    def test_bad_input_gets_an_error_and_the_server_lives_on(self):
        c = Client(self)
        c.raw("{nope")
        self.assertEqual(c.get()["error"]["code"], -32700)
        for bad in ("7", "[]", '{"id":1}', '{"jsonrpc":"2.0","id":null,"method":"ping"}', '{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}'):
            c.raw(bad)
            self.assertEqual(c.get()["error"]["code"], -32600, bad)
        c.raw('{"jsonrpc":"2.0","method":"notifications/whatever"}')
        c.raw('{"jsonrpc":"2.0","id":9,"result":{}}')
        self.assertEqual(c.ask("resources/list")["error"]["code"], -32601)
        self.assertEqual(c.ask("tools/call", {"name": "ftask_done"})["error"]["code"], -32602)
        self.assertEqual(c.ask("ping")["result"], {})

    def test_a_batch_is_answered_with_one_array(self):
        c = Client(self)
        c.initialize("2025-03-26")
        ping = {"jsonrpc": "2.0", "method": "ping"}
        note = {"jsonrpc": "2.0", "method": "notifications/whatever"}
        c.raw(json.dumps([dict(ping, id=101), note, 7, dict(ping, id=102, method="nope")]))
        got = c.get()
        self.assertEqual([m["id"] for m in got], [101, None, 102])
        self.assertEqual([m.get("error", {}).get("code") for m in got], [None, -32600, -32601])
        c.raw(json.dumps([note, note]))                         # nothing to answer: nothing is sent
        self.assertEqual(c.ask("ping")["result"], {})

    def test_a_batch_with_waits_answers_when_the_last_one_ends(self):
        c = Client(self)
        c.initialize("2025-03-26")
        c.tool("ftask_add", project="P", title="T", key="a/b/c")

        def wait(rid, timeout):
            return {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                    "params": {"name": "ftask_wait", "arguments": {"task": "a/b/c", "timeout_seconds": timeout}}}
        c.raw(json.dumps([wait(201, 60), wait(202, 1), {"jsonrpc": "2.0", "id": 203, "method": "ping"}]))
        self.assertEqual(c.ask("ping")["result"], {})           # other requests are still served meanwhile
        c.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 201}}))
        got = c.get()
        self.assertEqual(sorted(m["id"] for m in got), [202, 203])   # the cancelled one gets no answer

    def test_a_wait_that_cannot_start_is_an_error_and_the_batch_is_still_answered(self):
        import io
        from unittest import mock
        out = io.BytesIO()
        s = mcp.Server(self.db, out)
        wait = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ftask_wait", "arguments": {"task": "x"}}}
        with mock.patch.object(mcp.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            s.line(json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}, wait]).encode())
        got = json.loads(out.getvalue())
        self.assertEqual([(m["id"], "error" in m) for m in got], [(1, False), (2, True)])
        self.assertEqual((s._calls, s._threads), ({}, set()))

    def test_the_schemas_are_closed_and_match_the_checker(self):
        def walk(s):
            self.assertIn(s["type"], mcp._TYPES)
            if s["type"] == "object":
                self.assertIs(s["additionalProperties"], False)
                self.assertLessEqual(set(s["required"]), set(s["properties"]))
                for v in s["properties"].values():
                    walk(v)
            if s["type"] == "array":
                walk(s["items"])
        for t in mcp.TOOLS:
            walk(t["inputSchema"])

    def test_closing_the_input_ends_it_and_its_waits(self):
        c = Client(self)
        c.initialize()
        c.tool("ftask_add", project="P", title="T", key="p/t")
        c.send("tools/call", {"name": "ftask_wait", "arguments": {"task": "p/t", "timeout_seconds": 600}})
        store = st.Store(self.db)
        waiters = lambda: st.connect(self.db).execute("SELECT COUNT(*) FROM waiters").fetchone()[0]
        eventually(lambda: waiters() == 1)
        c.p.stdin.close()
        self.assertEqual(c.p.wait(10), 0)
        self.assertEqual(waiters(), 0)
        self.assertEqual(store.get("p/t")["status"], "open")


class ToolTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.c = Client(self)
        self.c.initialize()
        self.store = st.Store(self.db)

    def add(self, **kw):
        return self.c.tool("ftask_add", **dict({"project": "Website", "title": "Renew", "key": "website/renew"}, **kw))

    def test_question_wait_answer_handled(self):
        r = self.add(steps=[{"text": "Which day?", "choices": ["Sunday (recommended)", "Monday"]}])
        self.assertEqual(r["action"], "created")
        self.assertEqual(self.store.get("website/renew")["created_by"], f"{self.tmp.name}/test")
        self.assertEqual(self.add()["action"], "unchanged")
        # answered BEFORE the wait starts: the cursor from add still finds it
        self.store.set_answer("website/renew", 0, ["Monday"], actor="founder")
        w = self.c.tool("ftask_wait", task="website/renew", since=r["cursor"], **{"for": "answer"})
        self.assertEqual((w["timed_out"], w["events"][0]["by"], w["events"][0]["detail"]["step"]), (False, "human", 1))
        self.assertEqual(w["task"]["steps"][0]["answer"], ["Monday"])
        self.store.set_status("website/renew", "done", actor="founder")
        self.assertEqual(self.c.tool("ftask_wait", task="website/renew")["task"]["status"], "done")
        self.assertEqual([x["key"] for x in self.c.tool("ftask_news")["not_yet_handled"]], ["website/renew"])
        self.c.tool("ftask_handled", task="website/renew", text="Booked Monday")
        self.assertEqual(self.c.tool("ftask_news")["not_yet_handled"], [])
        self.assertIn("already done", self.add(why="again")["warning"])

    def test_wait_runs_beside_other_calls_and_wakes(self):
        self.add()
        wid = self.c.send("tools/call", {"name": "ftask_wait", "arguments": {"task": "website/renew", "timeout_seconds": 60}})
        self.assertEqual(len(self.c.tool("ftask_list")["tasks"]), 1)     # answered while the wait is still running
        time.sleep(0.5)
        self.store.set_status("website/renew", "done", actor="founder")
        m = self.c.get()
        self.assertEqual(m["id"], wid)
        self.assertFalse(json.loads(m["result"]["content"][0]["text"])["timed_out"])

    def test_wait_times_out_with_a_cursor_and_can_be_cancelled(self):
        self.add()
        w = self.c.tool("ftask_wait", key_prefix="website/", timeout_seconds=0)
        self.assertTrue(w["timed_out"])
        self.assertIn("call ftask_wait again", w["next"])
        rid = self.c.send("tools/call", {"name": "ftask_wait", "arguments": {"task": "website/renew"}})
        eventually(lambda: st.connect(self.db).execute("SELECT COUNT(*) FROM waiters").fetchone()[0] == 1)
        self.c.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": rid}}))
        eventually(lambda: st.connect(self.db).execute("SELECT COUNT(*) FROM waiters").fetchone()[0] == 0)
        self.assertEqual(self.c.ask("ping")["result"], {})               # the next message is the ping: no answer to rid
        self.c.fails(self, "ftask_wait")
        self.c.fails(self, "ftask_wait", task="website/renew", key_prefix="website/")

    def test_only_the_approved_text_comes_out_and_only_once(self):
        self.add(steps=[{"text": "Approve", "approve": True, "value": "Hello Sam", "to": "sam@example.com"}])
        ask = lambda: self.c.tool("ftask_approved", task="website/renew", step=1)
        self.assertIn("not decided", ask())
        self.store.set_approval("website/renew", 0, "refused")
        self.assertIn("refused", ask())
        self.store.set_approval("website/renew", 0, "changed", text="Hello Sam!")
        self.assertEqual((ask()["text"], ask()["edited_by_human"]), ("Hello Sam!", True))
        self.store.set_status("website/renew", "cancelled", actor="founder")
        self.assertIn("cancelled", ask())
        self.store.set_status("website/renew", "open", actor="founder")
        self.assertIn("asked again", ask())                 # reopening does not bring the approval back
        self.store.set_approval("website/renew", 0, "changed", text="Hello Sam!")
        self.assertTrue(self.c.tool("ftask_used", task="website/renew", step=1)["recorded"])
        self.assertIn("already used", ask())
        self.add(steps=[{"text": "Approve", "approve": True, "value": "Another text", "to": "sam@example.com"}])
        self.assertNotIn("Hello", str(ask()))

    def test_files_reply_and_close(self):
        f = self.tmp / "invoice.pdf"
        f.write_bytes(b"%PDF-1.4 x")
        self.add()
        r = self.c.tool("ftask_attach", task="website/renew", path=str(f), label="Invoice")
        self.assertEqual((r["from"], open(r["path"], "rb").read()), ("agent", b"%PDF-1.4 x"))
        self.c.tool("ftask_reply", task="website/renew", text="Here it is")
        t = self.c.tool("ftask_show", task="website/renew")
        self.assertEqual((t["files"][0]["name"], t["messages"][0]["text"]), ("invoice.pdf", "Here it is"))
        self.assertEqual(self.c.tool("ftask_close", task="website/renew", outcome="withdrawn", text="Not needed")["status"], "cancelled")
        self.c.fails(self, "ftask_close", task="website/renew", outcome="finished", text="x")
        self.store.upsert({"project": "P", "title": "An ask", "key": "ask/1"}, actor="founder")
        self.assertIn("human asked", self.c.tool("ftask_close", task="ask/1", outcome="withdrawn", text="no"))
        self.assertEqual(self.c.tool("ftask_close", task="ask/1", outcome="finished", text="Done it")["status"], "done")

    def test_closing_is_refused_whole_or_done_whole(self):
        self.add()
        self.store.add_message("website/renew", "Use the other card")
        self.c.tool("ftask_show", task="website/renew")
        self.store.add_message("website/renew", "Wait, one more thing")
        for outcome in ("finished", "withdrawn"):
            self.assertIn("wrote again", self.c.fails(self, "ftask_close", task="website/renew", outcome=outcome, text="All done"))
        t = self.store.get("website/renew")
        self.assertEqual((t["status"], [e["kind"] for e in self.store.events() if e["kind"] == "reply"]), ("open", []))       # no "All done" on a task that is not
        self.c.tool("ftask_show", task="website/renew")
        self.assertEqual(self.c.tool("ftask_close", task="website/renew", outcome="finished", text="Did that too")["status"], "done")
        self.store.set_status("website/renew", "open", actor="founder")
        self.store.set_status("website/renew", "cancelled", actor="founder")
        self.assertIn("already cancelled", self.c.fails(self, "ftask_close", task="website/renew", outcome="finished", text="x"))
        self.store.upsert({"project": "Agents", "title": "Agent: rebuild it", "key": "x/agents/b", "size": "build"}, actor="agent")
        self.assertIn("--evidence", self.c.fails(self, "ftask_close", task="x/agents/b", outcome="finished", text="x"))
        self.assertEqual(self.store.get("x/agents/b")["status"], "open")

    def test_cancelling_what_is_not_there_stops_nothing(self):
        self.add()
        rid = self.c.send("tools/call", {"name": "ftask_wait", "arguments": {"task": "website/renew"}})
        eventually(lambda: st.connect(self.db).execute("SELECT COUNT(*) FROM waiters").fetchone()[0] == 1)
        for other in (rid + 50, None, {}, [rid], str(rid)):
            self.c.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": other}}))
        self.c.raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled"}))
        self.assertEqual(self.c.ask("ping")["result"], {})
        self.store.set_status("website/renew", "done", actor="founder")
        self.assertEqual(self.c.get()["id"], rid)

    def test_an_agent_cannot_reach_past_its_own_side(self):
        for bad in ({"notify_cmd": "touch /tmp/x"}, {"created_by": "founder"}, {"status": "done"}, {"minutes": "10"},
                    {"minutes": True}, {"steps": [{"text": "x", "secret": {"name": "k"}}]}, {"steps": [{"value": "x"}]},
                    {"steps": "x"}, {"kind": "nope"}, {"steps": [{"text": "x", "link": "javascript:alert(1)"}]}):
            self.c.fails(self, "ftask_add", project="P", title="T", key="p/bad", **bad)
        self.assertEqual(self.c.tool("ftask_list", status="all")["total"], 0)
        c = Client(self, {"FTASK_BY": "human"})
        c.initialize()
        self.assertIn("reserved", c.tool("ftask_add", project="P", title="T", key="p/t"))
        c = Client(self)
        c.initialize(name="founder")
        c.tool("ftask_add", project="P", title="T", key="p/t")
        self.assertEqual(self.store.get("p/t")["created_by"], f"{self.tmp.name}/founder")

    def test_a_hook_that_prints_does_not_break_the_stream(self):
        self.write_hook("on-any", "echo NOISE; echo NOISE >&2\n")
        self.add()
        self.c.tool("ftask_close", task="website/renew", outcome="finished", text="did it")
        self.assertEqual(self.c.ask("ping")["result"], {})


class CursorTests(TempDbCase):
    def test_an_answer_given_while_the_add_is_still_returning_is_not_lost(self):
        """The human is quick: Done lands after the task is saved and before ftask_add returns its cursor."""
        from types import SimpleNamespace
        from unittest import mock
        from ftask import waiting
        store = st.Store(self.db)
        with mock.patch.object(st, "_alert", lambda t, path: st.Store(path).set_status(t["id"], "done", actor="founder")):
            r = mcp.t_add(store, {"project": "P", "title": "T", "key": "a/b/c"}, SimpleNamespace(actor="codex"))
        got = waiting.wait(store, ref=r["id"], since=r["cursor"], timeout=0)
        self.assertEqual((got["timeout"], [e["kind"] for e in got["events"]]), (False, ["done"]))


if __name__ == "__main__":
    unittest.main()
