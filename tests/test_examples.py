"""docs/EXTEND.md and examples/: the commands are run as the guide prints them, in a home folder of their own, and each example does what it says."""
import http.client
import http.server
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import zipfile
from datetime import date, timedelta
from pathlib import Path

from ftask import server

from helpers import FTASK, ROOT, WINDOWS, TempDbCase, eventually

GUIDE = (ROOT / "docs" / "EXTEND.md").read_text(encoding="utf-8")
RAW = re.search(r"(?m)^FROM=(https://raw\.githubusercontent\.com/\S+/main/examples)$", GUIDE)[1]
sys.path.insert(0, str(ROOT / "examples" / "chat-hook"))
import chat  # noqa: E402


def blocks(lang, part=GUIDE):
    """The code blocks of one language, without the indent of a list they are in."""
    return [re.sub("(?m)^" + m[1], "", m[3]) for m in re.finditer(r"(?ms)^( *)```(\w*)\n(.*?)^ *```$", part) if m[2] == lang]


def section(title):
    return GUIDE.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


class GuideTests(unittest.TestCase):
    def test_links_go_somewhere(self):
        def anchors(text):
            return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in re.findall(r"(?m)^#+ (.+)$", text)}
        for target in re.findall(r"\]\(([^)]+)\)", GUIDE):
            if target.startswith("https://"):
                continue
            path, _, anchor = target.partition("#")
            f = (ROOT / "docs" / path).resolve() if path else ROOT / "docs" / "EXTEND.md"
            self.assertTrue(f.exists(), target)
            if anchor:
                self.assertIn(anchor, anchors(f.read_text(encoding="utf-8")), target)

    def test_the_plugins_file_in_the_guide_is_the_example(self):
        self.assertEqual(json.loads(blocks("json")[0]), json.loads((ROOT / "examples/own-page/plugins.json").read_text(encoding="utf-8")))

    def test_every_download_is_a_file_we_have(self):
        got = re.findall(r"(?m)^ *get (\S+) ", GUIDE)
        self.assertEqual(len(got), 4)
        for f in got:
            self.assertTrue((ROOT / "examples" / f).is_file(), f)


class UpdateTests(unittest.TestCase):
    def test_the_package_puts_files_only_in_its_own_folder(self):
        """So an update, which replaces the files of the package, has nothing to do with the config folder."""
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src"
            shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(".git", "build", "dist", "*.egg-info", "__pycache__", "media", "vault"))
            r = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps", "-q", "-w", d, str(src)], capture_output=True, text=True)
            if r.returncode:
                self.skipTest("needs pip and setuptools 77 or newer: " + r.stderr[-200:])
            names = zipfile.ZipFile(next(Path(d).glob("*.whl"))).namelist()
        self.assertEqual([n for n in names if not re.match(r"ftask(-[\w.]+\.dist-info)?/", n)], [])


@unittest.skipIf(WINDOWS or sys.platform == "darwin", "the guide's commands are for a Linux shell; the config folder differs on a Mac")
class AsTheGuideSays(TempDbCase):
    """Everything in a home folder of its own, with the default folders, so the board, its hooks and its pages are found the ordinary way."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        (self.home / ".local" / "bin").mkdir(parents=True)
        shim = self.home / ".local" / "bin" / "ftask"
        shim.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(FTASK)} \"$@\"\n")
        shim.chmod(0o755)
        change = {"HOME": str(self.home), "PATH": f"{shim.parent}{os.pathsep}{os.environ['PATH']}", "FTASK_DB": None, "FTASK_HOOKS_DIR": None,
                  "XDG_CONFIG_HOME": None, "XDG_DATA_HOME": None, "FTASK_PLUGINS_FILE": None}
        for k, v in change.items():
            old = os.environ.get(k)
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k, None) if old is None else os.environ.__setitem__(k, old))
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.config = self.home / ".config" / "ftask"
        self.db = str(self.home / ".local/share/ftask/tasks.db")

    def sh(self, *scripts, input=""):
        setup = blocks("sh", section("Where your files go"))[0]
        self.assertIn(RAW, setup)
        r = subprocess.run(["sh", "-ec", "\n".join([setup.replace(RAW, (ROOT / "examples").as_uri()), *scripts])],
                           input=input, capture_output=True, text=True, timeout=60, cwd=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def ft(self, *args):
        r = subprocess.run(["ftask", *args], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def board(self):
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.sign_in()

    def ask(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body, {"Host": f"localhost:{self.port}", "Origin": f"http://localhost:{self.port}", **(headers or {})})
        r = c.getresponse()
        text = r.read().decode()
        c.close()
        return r.status, text, r

    def human(self, path, data):
        st, text, _ = self.ask("POST", path, json.dumps(data), {"Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token})
        self.assertEqual(st, 200, text)

    def chat_app(self, status=200):
        got = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(status)
                self.end_headers()

            def log_message(self, *a):
                pass
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (s.shutdown(), s.server_close()))
        return got, f"http://127.0.0.1:{s.server_address[1]}/secret-part"

    # ------------------------------------------------------------ your own page

    def test_own_page(self):
        self.sh(*blocks("sh", section("Your own page")))
        self.ft("add", "--project", "Shop <b>", "--title", "Send the <i>invoice</i>", "--key", "s/i")
        self.ft("done", "s/i")
        self.board()
        self.assertEqual(self.srv.app.plugins.errors, [])
        self.assertIn('href="/x/week"', self.ask("GET", "/")[1])
        st, page, _ = self.ask("GET", "/x/week")
        self.assertEqual(st, 200)
        self.assertIn("1 thing done in the last 7 days", page)
        self.assertIn("Send the &lt;i&gt;invoice&lt;/i&gt;", page)
        self.assertNotIn("<i>invoice", page)
        # the form, sent as the browser sends it: the cookie, and the token the board's script puts in the empty field
        self.assertRegex(page, r'name="_ftoken" value=""')
        form = {"what": "Fixed the <shelf>", "_ftoken": json.loads(self.ask("GET", "/api/form-token")[1])["token"]}
        st, _, r = self.ask("POST", re.search(r'action="([^"]+)"', page)[1], urllib.parse.urlencode(form),
                            {"Content-Type": "application/x-www-form-urlencoded",
                             "Cookie": f"ftask_session={self.srv.app.sessions.cookie_for(self.session_token)}"})
        self.assertEqual((st, r.getheader("Location")), (303, "/x/week"))
        page = self.ask("GET", "/x/week")[1]
        self.assertIn("2 things done", page)
        self.assertIn("Away from the board", page)
        self.assertIn("Fixed the &lt;shelf&gt;", page)
        # twelve at once: none is lost
        page_code = sys.modules["my_week"]
        ts = [threading.Thread(target=page_code.board_post, args=("/add", {"what": [f"n{i}"]})) for i in range(12)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(len(page_code.mine()), 13)
        # what the guide says about changing the file while the board runs
        f = self.config / "addons" / "my_week.py"
        f.write_text(f.read_text().replace("<h1>My week</h1>", "<h1>Seven days</h1>"))
        self.assertIn("<h1>Seven days</h1>", self.ask("GET", "/x/week")[1])
        # the same commands again keep the changed file
        self.assertEqual(self.sh(*blocks("sh", section("Your own page"))).count("kept your own"), 2)
        self.assertIn("Seven days", f.read_text())

    def test_the_first_block_pasted_into_zsh(self):
        zsh = shutil.which("zsh")
        if not zsh:
            self.skipTest("no zsh")
        r = subprocess.run([zsh, "-f", "-i"], input=blocks("sh", section("Where your files go"))[0] + '\nprint -r -- "C is [$C]"\nwhence -w get\n',
                           capture_output=True, text=True, timeout=20)
        self.assertIn(f"C is [{self.config}]", r.stdout)
        self.assertIn("get: function", r.stdout)
        self.assertNotIn("not found", r.stderr)

    # ------------------------------------------------------------ the chat message

    def test_chat_hook(self):
        got, url = self.chat_app()
        self.sh(*blocks("sh", section("A message in your chat app")), input=url + "\n")
        self.assertEqual((self.config / "chat-webhook").stat().st_mode & 0o777, 0o600)
        self.ft("add", "--project", "Shop", "--title", 'Send "it" & $(touch x)?', "--key", "s/q", "--step", "Now?", "--choice", "Yes, secretly", "--choice", "No",
                "--step", "Then tick this")
        t = json.loads(self.ft("show", "s/q", "--json"))
        self.board()
        self.human(f"/api/tasks/{t['id']}/answer", {"index": 0, "chosen": ["Yes, secretly"], "seen": t["steps"][0]})
        self.assertEqual(eventually(lambda: got), [{"text": 'Answered: Send "it" & $(touch x)? (Shop)'}])     # the answer itself stays here
        self.human(f"/api/tasks/{t['id']}/status", {"status": "done"})
        self.assertEqual(eventually(lambda: got[1:]), [{"text": 'Done: Send "it" & $(touch x)? (Shop)'}])

    def test_chat_hook_says_what_is_wrong_and_never_the_address(self):
        _, url = self.chat_app(status=404)
        self.sh(blocks("sh", section("A message in your chat app"))[0])
        self.board()
        log = Path(self.db).parent / "hooks.log"
        for n, (address, words) in enumerate([(None, "no webhook address yet"), ("http://example.com/secret-part", "has to start with https"),
                                              (url, "HTTP 404"), ("https://example.com/a\n/secret-part", "one line"), ("http://127.0.0.1:9/secret-part", "could not be reached")]):
            if address:
                (self.config / "chat-webhook").write_text(address)
            self.ft("add", "--project", "Shop", "--title", "T", "--key", f"s/{n}")
            t = json.loads(self.ft("show", f"s/{n}", "--json"))
            self.human(f"/api/tasks/{t['id']}/status", {"status": "done"})
            eventually(lambda: log.exists() and words in log.read_text())
        self.assertNotIn("secret-part", log.read_text())

    def test_each_chat_app_gets_its_own_form(self):
        self.assertEqual(chat.body("https://hooks.slack.com/services/x", "a <!channel> & b"), {"text": "a &lt;!channel&gt; &amp; b"})
        d = chat.body("https://discord.com/api/webhooks/1/x", "@everyone " + "x" * 3000)
        self.assertEqual((len(d["content"]), d["allowed_mentions"]), (2000, {"parse": []}))
        self.assertEqual(chat.body("https://chat.example.com/hooks/x", "a & b"), {"text": "a & b"})

    # ------------------------------------------------------------ the queue

    def runner(self, agent, *options, code=0):
        """The guide's own command, with a stand-in for the agent."""
        script = self.tmp / "agent.py"
        script.write_text("import os, subprocess, sys, time\nprompt = sys.argv[1]\nft = lambda *a: subprocess.run(['ftask', *a], check=True)\n" + agent)
        line = next(b for b in blocks("", section("A queue for your agents")) if b.startswith('"$C/addons'))
        self.assertTrue(line.startswith('"$C/addons/run_next.py" --lane chores -- claude -p "{prompt}"'))
        args = shlex.split(line.replace("$C", str(self.config)))
        self.cmd = [*args[:args.index("claude") - 1], *options, "--", sys.executable, str(script), "{prompt}"]
        r = subprocess.run(self.cmd, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def job(self, key="shop/agents/week"):
        return json.loads(self.ft("show", key, "--json"))

    def test_queue_done_and_empty(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        j = self.job()
        self.assertIn("finished", self.runner("ft('done', prompt.split()[1], '--evidence', prompt)\n"))
        after = self.job()
        self.assertEqual(after["status"], "done")
        self.assertIn(f"`ftask show {j['id']}`", after["note"])                     # the prompt names the job
        self.assertIn("nothing due", self.runner("raise SystemExit('never started')\n"))

    def test_queue_keeps_a_date_and_opens_it_on_the_day(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        key = "shop/agents/week"
        self.assertIn('--waiting-on "date 2027-01-15"', GUIDE)
        self.ft("add", "--key", key, "--project", "Agents", "--title", "x", "--waiting-on", f"date {date.today() + timedelta(days=1)}")
        self.assertIn("nothing due", self.runner("ft('done', prompt.split()[1])\n"))
        self.ft("add", "--key", key, "--project", "Agents", "--title", "x", "--waiting-on", f"date {date.today()}")
        self.runner("ft('done', prompt.split()[1])\n")
        self.assertEqual(self.job()["status"], "done")

    def test_queue_gives_a_failing_job_to_the_human_in_the_end(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        key = "shop/agents/week"
        for n in range(3):
            self.assertIn("exit code 3; again tomorrow", self.runner("sys.exit(3)\n", code=1))
            self.assertEqual((self.job()["status"], self.job()["defers"]), ("waiting", n + 1))
            self.assertIn("nothing due", self.runner("sys.exit(3)\n"))               # not again today
            self.ft("open", key)
        self.assertIn("given to you", self.runner("sys.exit(3)\n", code=1))
        self.assertIn("nothing due", self.runner("sys.exit(3)\n"))
        mine = json.loads(self.ft("list", "--project", "Queue", "--json"))
        self.assertEqual([t["title"] for t in mine], ["An agent could not finish: Sum up this week"])

    def test_queue_ends_an_agent_that_takes_too_long(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        out = self.runner("subprocess.Popen(['sleep', '77.7']); time.sleep(60)\n", "--minutes", "0", code=1)
        self.assertIn("stopped after 0 minutes", out)
        self.assertNotIn("77.7", subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout)

    def test_one_lane_does_one_job_at_a_time(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        self.ft("add", "--project", "Agents", "--key", "shop/agents/second", "--title", "Second", "--lane", "chores")
        self.ft("agent", "next", "--lane", "chores", "--by", "queue/chores")         # as if a run were still going
        self.assertIn("still hold", self.runner("raise SystemExit('never started')\n"))

    def test_queue_waits_for_the_human_without_a_run_a_day(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        ask = """import re
on = re.search(r'--on "answer KEY"', prompt)[0]
ft('add', '--project', 'Shop', '--title', 'How many?', '--key', 'shop/many')
ft('wait', prompt.split()[1], '--on', 'answer shop/many')
"""
        self.runner(ask)
        for _ in range(5):
            self.assertIn("nothing due", self.runner("sys.exit(3)\n"))
        self.assertEqual(self.job()["defers"], 1)
        self.ft("done", "shop/many")
        self.runner("ft('done', prompt.split()[1])\n")
        self.assertEqual(self.job()["status"], "done")

    def test_queue_recurring_and_a_lane_in_capitals(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        self.ft("add", "--project", "Agents", "--key", "shop/agents/week", "--title", "x", "--size", "recurring")
        self.runner("assert 'never mark it done' in prompt\nft('agent', 'defer', prompt.split()[1], '--until', '2099-01-01', '--reason', 'next')\n")
        self.ft("open", "shop/agents/week")
        self.assertIn("again tomorrow", self.runner("sys.exit(3)\n", "--lane", "Chores", code=1))

    def test_queue_a_missing_program_costs_no_job(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        r = subprocess.run([str(self.config / "addons/run_next.py"), "--lane", "chores", "--", "no-such-agent"], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, "no-such-agent was not found" in r.stderr), (1, True))
        self.assertEqual((self.job()["status"], self.job()["defers"], self.job()["claimed_by"]), ("open", 0, ""))

    def test_queue_one_run_at_a_time_and_no_agent_left_behind(self):
        self.sh(*blocks("sh", section("A queue for your agents")))
        flag, nap = self.tmp / "started", f"70.{os.getpid()}"       # a number of its own: ps shows the whole computer
        self.runner(f"open({str(flag)!r}, 'w').close(); subprocess.Popen(['sleep', '{nap}'])\nft('done', prompt.split()[1])\n")
        running = lambda what: what in subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout  # noqa: E731
        eventually(lambda: not running(f"sleep {nap}"))
        self.ft("open", "shop/agents/week")
        flag.unlink()
        (self.tmp / "agent.py").write_text(f"import subprocess, sys, time\nsubprocess.run(['ftask', 'done', sys.argv[1].split()[1]])\nopen({str(flag)!r}, 'w').close()\n"
                                           f"subprocess.run(['sleep', '{nap}'])\n")
        first = subprocess.Popen(self.cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        eventually(flag.exists, timeout=30)
        second = subprocess.run(self.cmd, capture_output=True, text=True, timeout=30)       # the job is done, its agent is not
        self.assertIn("still going", second.stdout)
        first.terminate()
        first.wait(15)
        eventually(lambda: not running(f"sleep {nap}"))

    # ------------------------------------------------------------ your own programs

    def test_a_script_that_asks_and_waits(self):
        self.board()
        out = []
        t = threading.Thread(target=lambda: out.append(self.sh(*blocks("sh", section("Your own programs")))))
        t.start()
        task = eventually(lambda: next(iter(json.loads(self.ft("list", "--project", "Shop", "--json"))), None))
        self.human(f"/api/tasks/{task['id']}/answer",
                   {"index": 0, "chosen": ["Not now"], "seen": task["steps"][0]})
        self.human(f"/api/tasks/{task['id']}/status", {"status": "done"})
        t.join(30)
        self.assertIn('"Not now"', out[0][out[0].index("{"):])


if __name__ == "__main__":
    unittest.main()
