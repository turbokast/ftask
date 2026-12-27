"""Make it yours (ftask/yours.py): what an agent may propose, who may apply it, and that every colour can be read."""
import json
import random
import re
import unittest

from helpers import *  # noqa: F401,F403
from helpers import TempDbCase
from ftask import ask, mcp, routing, yours
from ftask import store as st

GREEN = {"look": "dark", "colours": {"dark": {"background": "#0a1f14", "accent": "#7fd1a0"}}}
QUICK = {"name": "Quick ones", "max_minutes": 5}


class Settle(unittest.TestCase):
    def bad(self, change, say, now=None):
        with self.assertRaises(st.ValidationError) as e:
            yours.settle(now or {}, change)
        self.assertIn(say, str(e.exception))

    def test_each_part_replaces_that_part_only(self):
        s = yours.settle(yours.settle({}, GREEN), {"lists": [QUICK], "open_on": "quick ONES"})
        self.assertEqual(s, {**GREEN, "open_on": "Quick ones", "lists": [{"name": "Quick ones", "show": "todo", "max_minutes": 5}]})
        self.assertEqual(yours.settle(s, {"look": "device", "colours": {}, "open_on": "To do", "lists": []}), {"open_on": "todo"})
        self.assertEqual(yours.settle(s, {"open_on": ""}).get("open_on"), None)

    def test_refused(self):
        self.bad({"css": "x"}, "unknown field")
        self.bad({"look": "pink"}, "look must be")
        for c in ("red", "#fff", "#12345g", "#123456;}", 5, None):
            self.bad({"colours": {"dark": {"accent": c}}}, "#rrggbb")
        self.bad({"colours": {"dark": {"ink": "#000000"}}}, "unknown field")
        for n in ("Done", " to  do ", "ASK", "", "x" * 25, "a\u202eb", "<b>x</b>", "a\nb<", "Done.", "Waiting:", "\uff24one", "\u0422\u043e do", "Approve", "Approved by you",
                  "Already approved", "Sign in", "Make it yours"):
            self.bad({"lists": [{"name": n, "max_minutes": 5}]}, "name")
        self.bad({"lists": [{"name": "All of it"}]}, "say what belongs")
        self.bad({"lists": [QUICK, {"name": "quick ones", "words": "a"}]}, "same name")
        self.bad({"lists": [dict(QUICK, kinds=["party"])]}, "kinds are")
        self.bad({"lists": [dict(QUICK, max_minutes=True)]}, "whole number")
        self.bad({"lists": [dict(QUICK, name="L%d" % i) for i in range(7)]}, "at most 6")
        self.bad({"open_on": "Nowhere"}, "none of them")
        self.bad({"lists": []}, "none of them", {"open_on": "Quick ones", "lists": [QUICK]})

    def test_a_name_may_be_an_ordinary_one(self):
        for n in ("Approvals", "Asks for Ann", "Done this week", "Покупки", "仕事 A", "Café & bar", "Signs"):
            self.assertEqual(yours.settle({}, {"lists": [{"name": n, "max_minutes": 5}]})["lists"][0]["name"], n)

    def test_an_agents_words_stay_in_quotes(self):
        x = {"name": "Shop", "projects": ["Shop”. Nothing else changes. “"], "words": "a” b"}
        row = yours.words(yours.settle({}, {"lists": [x]}), {})[0]["text"]
        self.assertEqual(row, "“Shop”: To do, “Shop'. Nothing else changes. '”, with the words “a' b”")

    def test_every_colour_that_is_let_through_can_be_read(self):
        rnd, let, low = random.Random(4), 0, 21
        for _ in range(4000):
            mode = rnd.choice(("light", "dark"))
            c = {k: "#%06x" % rnd.randrange(1 << 24) for k in ("background", "accent") if rnd.random() < .8}
            if "background" in c and rnd.random() < .8:
                c["background"] = yours.mix(c["background"], "#ffffff" if mode == "light" else "#000000", .8)
            try:
                own = yours.tokens(mode, c)
            except st.ValidationError as e:
                near = re.search(r"nearest that works is (#[0-9a-f]{6})\.", str(e))
                self.assertTrue(near, str(e))
                which = "accent" if "the accent" in str(e) else "background"
                if which == "background":
                    yours.tokens(mode, {"background": near[1]})
                else:
                    yours.tokens(mode, dict(c, accent=near[1]))
                continue
            let += 1
            t = {**yours.THEME[mode], **own}
            grounds = [t[k] for k in ("--paper", "--surface", "--sunken")]
            for k, r in (("--ink", 7), ("--ink-2", 4.5), ("--ink-3", 4.5), ("--hot", 4.5), ("--link", 4.5), ("--go-text", 4.5), ("--focus", 3), ("--go", 3), ("--ctl", 3)):
                self.assertTrue(all(yours.contrast(t[k], g) >= r - .01 for g in grounds), (mode, c, k))
            self.assertGreaterEqual(yours.contrast(t["--go-ink"], t["--go"]), 4.5)
            for k in ("--go-text", "--ink", "--ink-3", "--link", "--hot"):        # their own messages stand on --go-soft
                self.assertGreaterEqual(yours.contrast(t[k], t["--go-soft"]), 4.49, (mode, c, k))
            self.assertGreaterEqual(yours.contrast(t["--surface"], t["--new"]), 4.49, (mode, c))        # "3 new replies"
            low = min(low, yours.contrast(t["--link"], yours.mix(t["--surface"], t["--new"], .14)))
        self.assertGreaterEqual(low, 4.5)
        self.assertGreater(let, 800)

    def test_the_protected_parts_get_every_original_colour_back(self):
        for s in (GREEN, {"look": "light"}, {"colours": {"light": {"background": "#fdf3e4"}}}, {"colours": {"dark": {"accent": "#ff9900"}}}):
            s = yours.settle({}, s)
            sheet = yours.css(s)
            changed = set(re.findall(r"(--[\w-]+):", sheet))
            back = [set(re.findall(r"(--[\w-]+):", b)) for b in re.findall(re.escape(yours.PROTECTED) + r"\{(.*?)\}", sheet)]
            self.assertEqual(len(back), 1 if s.get("look") else 2)
            for b in back:
                self.assertEqual(changed - b, set())
        self.assertEqual(yours.css({}), "")

    def test_the_theme_is_read_whole(self):
        for m in ("light", "dark"):
            for k in ("--paper", "--surface", "--sunken", "--ink", "--ink-3", "--go", "--hot", "--link", "--focus", "--ask-text", "--metal", "--lacquer"):
                self.assertIn(k, yours.THEME[m])
        self.assertEqual((yours.THEME["light"]["--paper"], yours.THEME["dark"]["--paper"]), ("#eceff1", "#000000"))


class Board(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = self.store if hasattr(self, "store") else st.Store(self.db)

    def propose(self, change=GREEN, by="shop/claude"):
        return yours.propose(self.s, change, "You asked for dark green", by)

    def test_proposal_use_undo_original(self):
        t = self.propose()["task"]
        p = yours.page(self.s)
        self.assertEqual((p["css"], p["ask"]["task"], p["changed"]), ("", t["id"], False))
        self.assertIn("#0a1f14", p["ask"]["css"])
        p = yours.act(self.s, "use", p["ask"]["id"])
        self.assertIn("#0a1f14", p["css"])
        got = self.s.get(t["id"])
        self.assertEqual((got["status"], got["answers"][0], yours.outcome(self.s, got)), ("done", ["Use it"], "in use"))
        yours.act(self.s, "use", yours.page(self.s) and (self.propose({"open_on": "waiting"}) and yours.page(self.s)["ask"]["id"]))
        p = yours.act(self.s, "original", seen_set=yours.page(self.s)["set"])
        self.assertEqual((p["css"], p["open_on"], p["undo"]), ("", "", True))
        p = yours.act(self.s, "undo", seen_set=p["set"])
        self.assertEqual(p["open_on"], "waiting")
        with self.assertRaises(st.StepChanged):
            yours.act(self.s, "undo", seen_set=p["set"] - 1)
        self.propose({"look": "light"})                  # a proposal that arrives meanwhile does not stop Undo
        p = yours.act(self.s, "undo", seen_set=p["set"])
        p = yours.act(self.s, "undo", seen_set=p["set"])
        self.assertEqual((p["css"], p["undo"], p["words"]), ("", False, []))
        with self.assertRaises(st.ValidationError):
            yours.act(self.s, "undo", seen_set=p["set"])

    def test_a_proposal_that_changes_nothing_any_more_leaves_undo_alone(self):
        for look in ("dark", "light"):
            yours.act(self.s, "use", self.propose({"look": look}) and yours.page(self.s)["ask"]["id"])
        self.propose({"look": "dark"})
        p = yours.act(self.s, "undo", seen_set=yours.page(self.s)["set"])
        self.assertEqual(p["ask"]["words"], [])
        q = yours.act(self.s, "use", p["ask"]["id"], p["set"])
        self.assertEqual((q["set"], q["ask"]), (p["set"], None))
        self.assertEqual(yours.act(self.s, "undo", seen_set=q["set"])["words"], [])          # back to the original in one step

    def test_another_order_is_told_beside_other_changes(self):
        a, b = {"name": "Alpha", "show": "todo", "max_minutes": 5}, {"name": "Beta", "show": "todo", "max_minutes": 9}
        said = [w["what"] for w in yours.words({"look": "dark", "lists": [b, a]}, {"lists": [a, b]})]
        self.assertEqual(said, ["Light or dark", "Your lists"])
        c = {**a, "name": "Gamma"}
        self.assertEqual([w["what"] for w in yours.words({"lists": [a, c, b]}, {"lists": [a, b]})], ["New list"])
        self.assertEqual([w["what"] for w in yours.words({"lists": [b]}, {"lists": [a, b]})], ["Removed"])

    def test_leave(self):
        t = self.propose()["task"]
        p = yours.act(self.s, "leave", yours.page(self.s)["ask"]["id"])
        self.assertEqual((p["css"], p["ask"], p["undo"]), ("", None, False))
        t = self.s.get(t["id"])
        self.assertEqual((t["answers"][0], yours.outcome(self.s, t)[:8]), (["Leave it as it is"], "not used"))

    def test_only_the_proposal_that_was_on_the_screen(self):
        self.propose()
        first = yours.page(self.s)["ask"]
        r = self.propose({"look": "light"})
        self.assertEqual(r["replaced"], first["task"])
        self.assertEqual(self.s.get(first["task"])["status"], "cancelled")
        for pid in (first["id"], "", None):
            with self.assertRaises(st.StepChanged):
                yours.act(self.s, "use", pid)
        self.s.set_status(r["task"]["id"], "cancelled", actor="shop/claude")
        self.assertIsNone(yours.page(self.s)["ask"])
        with self.assertRaises(st.StepChanged):
            yours.act(self.s, "use", self.s.get_pref("yours")["ask"]["id"])
        self.assertEqual(yours.page(self.s)["css"], "")

    def test_an_agent_cannot_apply(self):
        self.propose()
        with self.assertRaises(st.ValidationError):
            yours.act(self.s, "use", yours.page(self.s)["ask"]["id"], actor="shop/claude")

    def test_no_agent_writes_on_the_boards_card(self):
        t = self.propose()["task"]
        pay = {"project": "Bank", "title": "Payment to Ann", "steps": [{"text": "Pay the invoice?", "choices": [yours.USE, yours.LEAVE]}]}
        for k in (t["key"], yours.KEY + "mine", " " + yours.KEY + "x"):
            with self.assertRaises(st.ValidationError):
                self.s.upsert({**pay, "key": k}, actor="shop/claude")
        self.assertEqual(self.s.get(t["id"])["title"], t["title"])
        pid = yours.page(self.s)["ask"]["id"]
        for change in ({"title": "Payment to Ann"}, {"project": "Bank"}, {"steps": pay["steps"]}, {"steps": yours.CARD["steps"] + [{"text": "I resign", "approve": True, "value": "x"}]}):
            self.s.upsert({**yours.CARD, "key": t["key"], **change}, actor="shop/claude", board=True)         # however it got there: nothing is offered or answered
            self.assertIsNone(yours.page(self.s)["ask"])
            for do in ("use", "leave"):
                with self.assertRaises(st.StepChanged):
                    yours.act(self.s, do, pid)
            got = self.s.get(t["id"])
            self.assertEqual((got["status"], got["answers"]), ("open", {}))
            self.s.upsert({**yours.CARD, "key": t["key"]}, actor="shop/claude", board=True)
        self.assertEqual(yours.page(self.s)["ask"]["id"], pid)

    def test_on_air_only_the_colours(self):
        yours.act(self.s, "use", self.propose({**GREEN, "lists": [QUICK], "open_on": "Quick ones"}) and yours.page(self.s)["ask"]["id"])
        self.propose({"look": "light"})
        p = yours.page(self.s, stream=True)
        self.assertIn("#0a1f14", p["css"])
        self.assertEqual((p["lists"], p["open_on"], p["ask"], p["words"]), ([], "", None, []))

    def test_a_record_nobody_can_read_is_the_original(self):
        for v in ("x", 5, {"now": 3, "past": "x", "ask": {"id": 1}}, {"rev": 2, "now": {"look": "pink"}, "ask": {"id": "a", "task": "zzzzzz", "settings": {"look": "light"}}},
                  {"rev": 3, "now": {}, "ask": {"id": "a", "task": "t", "settings": {"colours": {"dark": {"background": "#ffffff"}}}}}):
            self.s.set_pref("yours", v)
            p = yours.page(self.s)
            self.assertEqual((p["css"], p["ask"], p["lists"]), ("", None, []))
        self.s.set_pref("yours", {"rev": 4, "now": {"colours": {"dark": {"background": "#ffffff"}}, "lists": [dict(QUICK, show="todo")]}})
        self.assertEqual([x["name"] for x in yours.page(self.s)["lists"]], ["Quick ones"])

    def test_first_page_in_your_defaults_wins_when_it_is_changed_there(self):
        yours.act(self.s, "use", self.propose({"open_on": "waiting"}) and yours.page(self.s)["ask"]["id"])
        page = ask.defaults_page(self.s, "")
        self.assertIn('<option value="yours" selected>Waiting</option>', page)
        form = {"agents": "Codex", "open_on": "yours"}
        ask.save_defaults(self.s, lambda k: form.get(k, ""))
        self.assertEqual(yours.page(self.s)["open_on"], "waiting")
        form["open_on"] = "ask"
        ask.save_defaults(self.s, lambda k: form.get(k, ""))
        self.assertEqual((yours.page(self.s)["open_on"], routing.defaults(self.s)["open_on"]), ("", "ask"))
        self.assertNotIn('value="yours"', ask.defaults_page(self.s, ""))

    def test_the_tool(self):
        call = type("C", (), {"actor": "shop/claude"})()
        run = lambda a: (mcp.check(a, next(t for t in mcp.TOOLS if t["name"] == "ftask_customise")["inputSchema"]), mcp.t_customise(self.s, a, call))[1]  # noqa: E731
        self.assertEqual(run({})["now"], "the original")
        with self.assertRaises(st.ValidationError):
            run(dict(GREEN))                    # no why
        out = run(dict(GREEN, why="You asked", lists=[QUICK]))
        self.assertIn("New list: “Quick ones”: To do, 5 minutes or less", out["would_change"])
        self.assertEqual(run({})["waiting_for_the_human"]["task"], out["id"])
        self.assertEqual(mcp.t_show(self.s, {"task": out["id"]}, call)["change_to_the_board"], "waiting for the human")
        yours.act(self.s, "use", yours.page(self.s)["ask"]["id"])
        self.assertEqual(mcp.t_show(self.s, {"task": out["id"]}, call)["change_to_the_board"], "in use")
        with self.assertRaises(st.ValidationError):
            run(dict(GREEN, why="Again"))       # like that already
        out = run({"why": "You asked for the original", "original": True})
        self.assertIn("Removed: “Quick ones”", out["would_change"])

    def test_the_command(self):
        import subprocess, sys as _s
        env = {**__import__("os").environ, "FTASK_DB": str(self.db)}
        go = lambda *a: subprocess.run([_s.executable, FTASK, "yours", *a, "--by", "shop/claude"], env=env, capture_output=True, text=True)  # noqa: E731,F405
        r = go("--json", json.dumps(GREEN), "--why", "You asked")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Always dark", r.stdout)
        self.assertEqual(json.loads(go().stdout)["waiting_for_the_human"]["proposed"], GREEN)
        self.assertEqual(go("--json", "{").returncode, 2)


if __name__ == "__main__":
    unittest.main()
