"""The opt-in wake-up through tmux (ftask/tmux.py), with a real tmux server of its own and a stand-in agent."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import FTASK, ROOT, WINDOWS, config_env, eventually
from ftask import hooks, tmux
from ftask import store as st

# A terminal agent: an input box, or a question that a letter, a digit or Enter approves. argv: how it behaves, then the command that asks the human
AGENT = r'''
import os, subprocess, sys, termios, tty
how, out, box, asked = sys.argv[1], sys.argv[2], "", False
subprocess.run(sys.argv[3:], check=True, capture_output=True)
tty.setraw(0)
def say(name, text):
    with open(os.path.join(out, name), "a") as f: f.write(text + "\n")
def draw():
    s = "\x1b[2J\x1b[Hstand-in agent\r\n"
    if how == "ghost" and not box: s += "> try something\r\n"
    elif how == "known" or asked: s += "Proceed?\r\n > 1. Go\r\n   2. Stop\r\n"
    elif how == "unknown": s += "Overwrite the file? [Go]  Stop\r\n"
    if how == "both": s += "> " + box + "\r\n"
    elif how == "asks": s += "Overwrite the file? [Go]  Stop\r\n> " + box + "\r\n" if asked else "> " + box + "\r\n"
    elif not asked and how not in ("known", "unknown", "ghost"): s += "> " + box.replace("\n", "\r\n  ") + "\r\n"
    elif how == "ghost" and box: s += "> " + box + "\r\n"
    os.write(1, s.encode())
box = {"draft": "half a thought", "newline": "delete it\n", "bang": "!", "full": "x" * 98, "blank": "delete it\n\n", "below": "\ndelete it"}.get(how, "")
if how == "sleepy": import time; draw(); say("ready", "1"); time.sleep(6)
if how == "framed":
    box, plain = "half a thought", draw
    def draw(): os.write(1, ("\x1b[2J\x1b[H╭" + "─" * 60 + "╮\r\n│ > " + box.ljust(57) + "│\r\n╰" + "─" * 60 + "╯\r\n").encode())
draw(); say("ready", "1")
while True:
    for c in os.read(0, 4096).decode():
        if how in ("known", "unknown") or (asked and how not in ("both", "asks")):
            if c in "ya1\r": say("approved", repr(c))
        elif c == "\x7f": box = box[:-1]
        elif c == "\r":
            say("approved" if asked else "sent", box); box = ""
        elif c == "\x03": sys.exit()
        elif how == "typed" and c == "." and box.endswith("act on it"): box += ".do not"
        else: box += c
    if how in ("late", "both", "asks") and "act on it." in box: asked = True
    draw()
'''


@unittest.skipIf(WINDOWS or not shutil.which("tmux") or not shutil.which("ps"), "needs tmux")
class TmuxTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ftw")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.sock = str(self.tmp / "s")
        env = {**config_env(self.tmp / "config", self.tmp / "data"), "HOME": str(self.tmp)}
        drop = ("FTASK_DB", "FTASK_BY", "FTASK_IN_HOOK", "FTASK_NOTIFY_ON", "FTASK_HOOKS_DIR", "TMUX", "TMUX_PANE", "AI_AGENT", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in drop:
            os.environ.pop(k, None)
        from ftask import paths
        self.cfg = paths.config_dir()
        self.cfg.mkdir(parents=True)
        self.db = str(paths.real_db_path())
        self.setting(["standin"])
        for name, v in (("QUIET_S", 0.3), ("TYPED_S", 0)):
            q = mock.patch.object(tmux, name, v)
            q.start()
            self.addCleanup(q.stop)
        self.addCleanup(self.tm, "kill-server")
        self.s = st.Store(self.db)

    def setting(self, v):
        (self.cfg / "settings.json").write_text(json.dumps({"wake_tmux": v} if v else {}))

    def tm(self, *a):
        return subprocess.run(["tmux", "-S", self.sock, "-f", "/dev/null", *a], capture_output=True, text=True).stdout

    def agent(self, how, key="t/q", wrap="exec ", width="100", tail=""):
        """Start the stand-in in a pane of its own; it puts a task on the board itself."""
        out = self.tmp / key.replace("/", "-")
        out.mkdir()
        (self.tmp / "standin.py").write_text(AGENT)
        cmd = f"{wrap}{sys.executable} {self.tmp}/standin.py {how} {out} {sys.executable} {FTASK} add --project T --title Q --key {key} --by t/agent{tail}"
        self.tm("new-session", "-d", "-x", width, "-y", "20", "-s", key.replace("/", "-"), "sh", "-c", cmd)
        eventually((out / "ready").exists, 20)
        return out

    def owner(self, key="t/q"):
        row = self.s._conn().execute("SELECT context FROM owners WHERE task_id=?", (self.s.get(key)["id"],)).fetchone()
        return json.loads(row["context"]) if row else {}

    def human(self, key="t/q", text="blue; rm -rf / `id`"):
        """Their message, without the wake-up that the board would start; returns its number."""
        with mock.patch.object(tmux, "after_commit"):
            return self.s.add_message(key, text, actor="founder")["seq"]

    def once(self, key="t/q", seq=None):
        """One try: what _wake says, or the reason it would wait for."""
        class Waits(Exception):
            pass
        real, seq = time.sleep, seq or self.human(key)

        def sleep(s):
            if s >= 3:
                raise Waits(sys._getframe(1).f_locals.get("why"))
            real(s)
        with mock.patch.object(tmux.time, "sleep", sleep):
            try:
                return tmux.run(self.db, self.s.get(key)["id"], seq, settle=0)
            except Waits as e:
                return "waits: %s" % e

    def test_the_pane_is_known_and_our_line_is_sent_never_their_words(self):
        out = self.agent("box")
        own = self.owner()
        self.assertRegex(own["tmux_pane"], r"^%\d+$")
        self.assertEqual(own["tmux"].split(",")[0], self.sock)
        self.assertIn("typed into pane", self.once())
        sent = eventually(lambda: (out / "sent").exists() and (out / "sent").read_text())
        tid = self.s.get("t/q")["id"]
        self.assertRegex(sent, r"^---- ftask [0-9a-f]{4}: your human wrote to you on task %s\. Run ftask show %s .*act on it\.\n$" % (tid, tid))
        self.assertLess(len(sent), 150)
        self.assertNotIn("blue", sent)
        self.assertEqual(self.s.get("t/q")["thread"][0]["status"]["delivered"]["how"], "pushed")

    def test_a_suggestion_in_the_box_is_no_draft_and_a_narrow_pane_works(self):
        out = self.agent("ghost", width="42")
        self.assertIn("typed into pane", self.once())
        eventually((out / "sent").exists)

    def test_an_open_question_is_never_answered(self):
        for how, _ in (("known", "waits: a question is open"), ("unknown", "waits: it takes no text"),
                         ("late", "waits: "), ("both", "waits: the screen changed"), ("asks", "waits: the screen changed"),
                         ("typed", "waits: the screen changed")):
            with self.subTest(how):
                out = self.agent(how, "t/" + how)
                state = {}
                for _ in range(2):                              # and not on the next try either
                    pane = tmux.Pane(self.owner("t/" + how), {"standin"}, state)
                    got = pane.type(tmux.LINE.format(mark="0a1b", id="abc234", did="marked task abc234 done"), "0a1b")
                    state = pane.state()
                    self.assertTrue(got)
                    time.sleep(0.2)
                time.sleep(0.3)
                self.assertFalse((out / "approved").exists(), how)
                self.assertFalse((out / "sent").exists(), how)

    def test_a_draft_stays_as_it_was(self):
        for how, box in (("draft", "> half a thought\n"), ("newline", "> delete it\n"), ("bang", "> !\n"), ("full", "> " + "x" * 98 + "\n"),
                         ("blank", "> delete it\n"), ("below", "  delete it\n"), ("framed", "│ > half a thought  ")):
            with self.subTest(how):
                out = self.agent(how, "t/" + how)
                self.assertIn("there is a draft", self.once("t/" + how))
                eventually(lambda: box in self.tm("capture-pane", "-p", "-t", "t-" + how) and "--" not in self.tm("capture-pane", "-p", "-t", "t-" + how))
                self.assertFalse((out / "sent").exists())

    def test_what_an_earlier_try_left_in_the_box_is_cleared(self):
        for i, left in enumerate(("----", "--------", "---- ftask 0a1b: your human wro", "-------- ftask 0a1b: your", tmux.LINE.format(mark="0a1b", did="marked task abc234 done", id="abc234"))):
            with self.subTest(left):
                out = self.agent("box", "t/l%d" % i)
                self.tm("send-keys", "-t", "t-l%d" % i, "-l", "--", left)
                eventually(lambda: tmux._box(self.tm("capture-pane", "-p", "-t", "t-l%d" % i)) == tmux._flat(left))
                self.assertIn("typed into pane", self.once("t/l%d" % i))
                self.assertEqual(eventually(lambda: (out / "sent").exists() and (out / "sent").read_text()).count("--"), 2)

    def test_dashes_that_showed_late_are_taken_out_of_a_draft(self):
        self.agent("draft")
        self.tm("send-keys", "-t", "t-q", "-l", "--", "--------")          # two tries that saw nothing
        eventually(lambda: "thought--------" in self.tm("capture-pane", "-p", "-t", "t-q"))
        pane = tmux.Pane(self.owner(), {"standin"}, {"owed": 2})
        self.assertIn("there is a draft", pane.type("---- x", "x"))
        eventually(lambda: "> half a thought\n" in self.tm("capture-pane", "-p", "-t", "t-q"))
        self.assertEqual(pane.state()["owed"], 0)

    def test_the_next_answer_knows_what_stopped_the_one_before(self):
        out = self.agent("asks")
        self.assertIn("the screen changed", self.once())
        self.assertIn("what turned up", self.once())
        self.assertFalse((out / "approved").exists())
        self.assertNotIn("----", self.tm("capture-pane", "-p", "-t", "t-q"))
        self.assertNotIn(b"Overwrite", b"".join(f.read_bytes() for f in (Path(self.db).parent / "agents").iterdir()))

    def test_words_behind_our_line_are_not_erased(self):
        out = self.agent("box")
        self.tm("send-keys", "-t", "t-q", "-l", "--", tmux.LINE.format(mark="0a1b", did="marked task abc234 done", id="abc234") + " But first the invoices")
        time.sleep(0.2)
        self.assertIn("there is a draft", self.once())
        time.sleep(0.3)
        self.assertIn("But first the invoices\n", self.tm("capture-pane", "-p", "-t", "t-q"))
        self.assertFalse((out / "sent").exists())

    def test_an_agent_that_does_not_read_for_a_while_hears_it_later(self):
        out = self.agent("sleepy")
        self.assertIn("waits: it takes no text", self.once())
        eventually(lambda: self.tm("capture-pane", "-p", "-t", "t-q").rstrip().endswith(">"))
        time.sleep(3)
        self.assertIn("typed into pane", self.once())
        self.assertEqual(eventually(lambda: (out / "sent").exists() and (out / "sent").read_text()).count("--"), 2)

    def test_nothing_is_typed_into_the_shell_an_agent_left(self):
        self.agent("box", wrap="")
        self.tm("respawn-pane", "-k", "-t", "t-q", "cat > %s/typed" % self.tmp)       # the same pane, another program
        eventually((self.tmp / "typed").exists)
        self.assertEqual(self.once(), "the agent has gone")
        self.assertEqual((self.tmp / "typed").read_text(), "")

    def test_nor_when_the_launcher_becomes_the_shell(self):
        self.agent("box", wrap="", tail="; PS1='> ' exec sh -i")
        self.tm("send-keys", "-t", "t-q", "C-c")
        eventually(lambda: self.tm("display-message", "-p", "-t", "t-q", "#{pane_current_command}").strip() in ("sh", "dash", "bash"))
        self.assertEqual(self.once(), "the agent has gone")
        self.assertNotIn("----", self.tm("capture-pane", "-p", "-t", "t-q"))

    def test_an_answer_somebody_else_only_read_still_goes_out(self):
        self.agent("box")
        for actor, moot in (("other/agent", ""), ("cron/nightly", ""), ("t/agent", "an agent is on it")):
            with mock.patch.dict(os.environ, {"FTASK_UNATTENDED_ACTORS": "cron/"}):
                seq = self.human()
                self.s.mark_seen("t/q", actor) if actor != "cron/nightly" else self.s.add_reply("t/q", "hi", actor=actor)
                self.assertEqual(tmux._moot(self.s._conn(), self.s.get("t/q")["id"], seq, False), moot, actor)

    def test_another_session_with_the_same_name_that_only_read_it_does_not_stop_it(self):
        self.agent("box")
        def by(session, fn, *a, **kw):
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session}):
                return fn(*a, **kw)
        for owner, reader, moot in (("one", "two", ""), ("one", "", ""), ("", "two", ""), ("one", "one", "an agent is on it"), ("", "", "an agent is on it")):
            by(owner, self.s.add_reply, "t/q", "a question", actor="t/agent")
            seq = self.human()
            by(reader, self.s.mark_seen, "t/q", "t/agent")
            self.assertEqual(tmux._moot(self.s._conn(), self.s.get("t/q")["id"], seq, False), moot, (owner, reader))

    def test_the_owner_that_reads_after_a_namesake_needs_no_line(self):
        self.agent("box")
        def seen(session):
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session}):
                self.s.mark_seen("t/q", "t/agent")
        seq = self.human()
        seen("two")
        seen("")                                                # the agent in the pane has no session here
        self.assertEqual(tmux._moot(self.s._conn(), self.s.get("t/q")["id"], seq, False), "an agent is on it")

    def test_the_line_is_typed_although_a_namesake_read_the_message(self):
        out = self.agent("box")
        seq = self.human()
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "two"}):
            self.s.mark_seen("t/q", "t/agent")
        self.assertTrue(self.once(seq=seq).startswith("typed into pane"), out)

    def test_who_sent_the_approved_text_does_not_become_the_one_to_wake(self):
        self.agent("box")
        with st._Tx(c := self.s._conn()):
            st._event(c, self.s.get("t/q")["id"], "mail/sender", "used", {})
        seq = self.human()
        self.s.mark_seen("t/q", "mail/sender")
        self.assertEqual(tmux._moot(self.s._conn(), self.s.get("t/q")["id"], seq, False), "")

    def test_an_agent_behind_another_program_or_a_pane_in_copy_mode_waits(self):
        self.agent("box")
        self.tm("copy-mode", "-t", "t-q")
        self.assertEqual(self.once(), "waits: not in front")
        self.tm("send-keys", "-t", "t-q", "-X", "cancel")
        real = tmux._processes
        with mock.patch.object(tmux, "_processes", lambda: {k: (a, b, 1, t, n) for k, (a, b, c, t, n) in real().items()}):
            self.assertEqual(self.once(), "waits: not in front")

    def test_a_new_tmux_server_on_the_same_socket_is_not_the_old_one(self):
        self.agent("box")
        own = self.owner()
        own["tmux"] = own["tmux"].replace("," + own["tmux"].split(",")[1] + ",", ",1,")
        self.assertTrue(tmux.Pane(own, {"standin"}).gone())

    def test_not_needed_when_an_agent_is_on_it_or_something_later_carries_it(self):
        self.agent("box")
        seq = self.human()
        self.s.add_reply("t/q", "on it", actor="t/agent")
        self.assertEqual(self.once(seq=seq), "not needed: an agent is on it")
        seq = self.human()
        self.human()
        self.assertEqual(self.once(seq=seq), "not needed: a later event carries it")

    def test_only_the_settings_file_switches_it_on(self):
        self.agent("box")
        seq = self.human()
        for v in (None, "standin", True, "all", {"standin": 1}, [], ["bash", 3]):
            self.setting(v)
            self.assertEqual(self.once(seq=seq), "off", v)
        self.setting(["other"])
        self.assertEqual(self.once(seq=seq), "waits: not in front")
        self.setting(["standin"])
        self.assertEqual(tmux.programs(self.tmp / "other.db"), set())

    def test_the_board_starts_it_and_leaves_an_agent_that_waits_alone(self):
        out = self.agent("box")
        with mock.patch.object(tmux.subprocess, "Popen") as popen:
            wid = self.s.register_waiter(self.s.get("t/q")["id"], None, "any")
            self.s.add_message("t/q", "one", actor="founder")
            popen.assert_not_called()
            self.s.unregister_waiter(wid)
            os.environ["FTASK_NOTIFY_ON"] = "close"
            self.s.set_note("t/q", "a note", actor="founder")
            popen.assert_not_called()
            self.s.add_reply("t/q", "on it", actor="t/agent")
            popen.assert_not_called()
        self.s.set_status("t/q", "done", actor="founder")               # the whole way, with its own waits
        self.assertIn("marked task", eventually(lambda: (out / "sent").exists() and (out / "sent").read_text(), 30))
        log = hooks.log_path(self.db)
        eventually(lambda: log.exists() and "typed into pane" in log.read_text())


class ScreenTests(unittest.TestCase):
    def test_a_question_and_what_only_looks_like_one(self):
        for text in (" ❯ 1. Yes\n   2. No", "  1. Yes\n❯ 2. No", "> Yes, I trust this folder\n  No, exit", " ❯ No, exit\n   Yes, I trust", "x\n esc to cancel",
                     "Press enter to confirm", "↑/↓ Navigate · enter Confirm", "Proceed? (y/N)", "Allow once"):
            self.assertTrue(tmux._question(text), text)
        for text in ("> yes\n\nNo problem, working on it\n> ", "● No changes needed. I asked on the board.", "● 1. First\n  2. Second", "esc to interrupt",
                     "> 1. fix the login page\n  2. ask me which colour\n\ndone\n───\n> \n───", "Press enter to confirm" + "\nwords" * 30):
            self.assertFalse(tmux._question(text), text)

    def test_what_is_in_the_input_box(self):
        edge = "\n" + "─" * 40
        for text, box in (("❯ ----", "----"), ("│ > ----     │", "----"), ("› ----\n\n  model", "----"), ("> ----" + "\n" + "-" * 40, "----"), ("> a ----", "a----"),
                          ("$ ----", None), (">>> ----", None), ("> \n\n  a\n\n  b" + edge + "\n  status", "ab"), ("> old\nsaid\n> " + edge, ""), ("> two\n  rows\n\nstatus", "tworows")):
            self.assertEqual(tmux._box(text), box, text)

    def test_only_our_own_line_is_ours(self):
        line = tmux._flat(tmux.LINE.format(mark="0a1b", did="wrote to you on task abc234", id="abc234"))
        for n in range(4, len(line) + 1):
            self.assertTrue(tmux._is_ours(line[:n]), line[:n])
        for text in ("", None, "---", "-----", line + "and", line[:30] + "x", "----ftaskisgood", "----todo"):
            self.assertFalse(tmux._is_ours(text), text)

    def test_the_name_of_a_program(self):
        for command, name in (("agy", "agy"), ("/usr/bin/codex --x", "codex"), ("node /usr/lib/bin/copilot -p", "copilot"), ("python3 /x/aider.py", "aider"), ("python3.12 -m aider --x", "aider"),
                              ("/opt/homebrew/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python /x/bin/aider", "aider"), ("node --no-warnings /usr/bin/gemini", "gemini"), ("node", "node"), ("-zsh", "zsh")):
            self.assertEqual(tmux._name(command), name)


class HereTests(unittest.TestCase):
    """Which program in the pane is the agent."""

    def here(self, procs, names=("agy",), **env):
        tmux._here.clear()
        self.addCleanup(tmux._here.clear)
        me = os.getpid()
        with mock.patch.object(tmux, "_processes", lambda: {(me if k == "me" else k): v for k, v in procs.items()}), \
                mock.patch.object(tmux, "programs", lambda db: set(names)), mock.patch.object(tmux.osdep, "WINDOWS", False), \
                mock.patch.dict(os.environ, {"TMUX_PANE": "%3", "TMUX": "/tmp/t,9,0", **env}):
            return tmux.here("db").get("tmux_agent")

    SHELL = {20: (9, 20, 40, "pts/1", "zsh"), 9: (1, 9, -1, "?", "tmux: server")}

    def test_the_nearest_program_with_that_name(self):
        agent = {40: (20, 40, 40, "pts/1", "agy"), **self.SHELL}
        self.assertEqual(self.here({"me": (41, 500, -1, "?", "python3"), 41: (40, 500, -1, "?", "sh"), **agent}), "40")
        self.assertEqual(self.here({"me": (41, 500, 500, "pts/7", "python3"), 41: (40, 500, 500, "pts/7", "bash"), **agent}), "40")   # a terminal of its own
        self.assertEqual(self.here({"me": (40, 40, 40, "pts/1", "ftask"), **agent}), "40")                                            # ftask mcp
        self.assertIsNone(self.here({"me": (40, 500, -1, "?", "python3"), **agent}, names=()))
        self.assertIsNone(self.here({"me": (40, 500, -1, "?", "python3"), **agent}, names=["codex"]))
        self.assertEqual(self.here({"me": (41, 40, 40, "pts/1", "python3"), 41: (40, 40, 40, "pts/1", "helper"), **agent}), "40")         # started through a helper

    def test_no_agent_no_pane(self):
        self.assertIsNone(self.here({"me": (40, 500, -1, "?", "x"), 40: (1, 40, -1, "?", "agy")}))
        self.assertIsNone(self.here({"me": (2, 500, -1, "?", "x")}))                     # a container sees only itself
        self.assertIsNone(self.here({}))
        self.assertIsNone(self.here({"me": (20, 500, 500, "pts/1", "ftask"), 20: (1, 20, 500, "pts/1", "zsh")}))      # a person at the prompt
        self.assertIsNone(self.here({"me": (30, 500, 500, "pts/7", "ftask"), 30: (31, 30, 500, "pts/7", "bash"), 31: (20, 31, 31, "pts/1", "script"), **self.SHELL}))

    def test_odd_values_are_not_kept(self):
        me = {"me": (40, 500, -1, "?", "x"), 40: (1, 40, 40, "pts/1", "agy")}
        self.assertIsNone(self.here(me, TMUX_PANE="%3; kill-server"))
        self.assertIsNone(self.here(me, TMUX="elsewhere"))


if __name__ == "__main__":
    unittest.main()
