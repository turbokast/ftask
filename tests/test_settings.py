"""settings.py: the names ftask uses for the agents' own tasks come from the user's settings.json or FTASK_* variables,
with neutral defaults; nothing about one user, company, product or channel is built in."""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

from helpers import ROOT, TempDbCase, WINDOWS, config_env
from ftask import settings

VARS = tuple(settings.ENV.values())


class SettingsTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, config_env(self.tmp / "cfg"))
        self.env.start()
        self.addCleanup(self.env.stop)
        for v in VARS:
            os.environ.pop(v, None)
        settings._cache.update(key=None, value=None)

    def write(self, data):
        d = self.tmp / "cfg" / "ftask"
        d.mkdir(parents=True, exist_ok=True)
        (d / "settings.json").write_text(json.dumps(data))
        settings._cache.update(key=None, value=None)

    def test_defaults_are_neutral(self):
        self.assertEqual(settings.get(), settings.DEFAULTS)
        agent = settings.is_agent_task
        self.assertTrue(agent({"project": "Agents"}))
        self.assertTrue(agent({"key": "me/agents/chase"}))
        self.assertTrue(agent({"key": "agents/chase"}))
        self.assertTrue(agent({"waiting_on": settings.deferred_waiting_on("2027-01-04")}))
        self.assertFalse(agent({"title": "Agent: tidy"}))          # no title prefix unless the user sets one
        self.assertFalse(agent({"title": "Bot: tidy", "project": "Bot ops", "key": "me/bot-ops/x"}))
        self.assertFalse(agent({"project": "Agents of change"}))   # the project must match exactly
        self.assertFalse(agent({"key": "me/myagents/x"}))

    def test_settings_file_and_env(self):
        self.write({"agent_project": "Bots", "agent_key_part": "/bot-queue/", "agent_title_prefix": "Bot:",
                    "agent_marker": "bot does this", "default_line": "general", "nonsense": "x", "agent_project_x": 1})
        s = settings.get()
        self.assertEqual((s["agent_project"], s["agent_key_part"], s["default_line"]), ("Bots", "bot-queue", "general"))
        self.assertNotIn("nonsense", s)
        self.assertTrue(settings.is_agent_task({"title": "bot: tidy"}))
        self.assertTrue(settings.is_agent_task({"key": "me/bot-queue/x"}))
        self.assertFalse(settings.is_agent_task({"project": "Agents"}))
        self.assertEqual(settings.deferred_waiting_on("2027-01-04"), "date 2027-01-04 (bot does this)")
        self.assertEqual(settings.key_without_agent_part("me/bot-queue/x"), "me")
        with mock.patch.dict(os.environ, {"FTASK_AGENT_PROJECT": "Robots"}):
            self.assertEqual(settings.get()["agent_project"], "Robots")       # env wins over the file
        self.assertEqual(settings.get()["agent_project"], "Bots")

    def test_the_ask_key_prefix_is_a_setting(self):
        from ftask import ask
        self.assertEqual(ask.key_prefix(), "ask/")
        self.write({"ask_key_prefix": "/me/asks"})
        self.assertEqual(ask.key_prefix(), "me/asks/")
        self.assertTrue(ask.is_ask({"key": "me/asks/0123456789ab"}))
        self.assertFalse(ask.is_ask({"key": "ask/0123456789ab"}))
        self.assertEqual(settings.public()["ask_key_prefix"], "me/asks/")

    def test_a_broken_file_falls_back_to_the_defaults(self):
        d = self.tmp / "cfg" / "ftask"
        d.mkdir(parents=True)
        (d / "settings.json").write_text("{not json")
        self.assertEqual(settings.get(), settings.DEFAULTS)

    def test_the_page_gets_the_agent_names_escaped(self):
        self.write({"agent_project": "</script><b>x"})
        pub = settings.public()
        self.assertEqual(set(pub), {"agent_project", "agent_key_part", "agent_title_prefix", "agent_marker", "ask_key_prefix", "timezone"})
        ui = (ROOT / "ftask" / "ui.html").read_text()
        self.assertIn('id="agentcfg"', ui)
        self.assertNotIn("isClaudeTask", ui)
        src = (ROOT / "ftask" / "server.py").read_text()
        self.assertIn('html.replace("__AGENTCFG__"', src)

    def test_agent_defer_uses_the_marker(self):
        self.write({"agent_marker": "bot does this", "agent_project": "Bots"})
        env = {**os.environ, "FTASK_DB": str(self.db), "PYTHONPATH": str(ROOT)}
        run = lambda *a: subprocess.run([sys.executable, "-m", "ftask", *a], env=env, capture_output=True, text=True)
        r = run("add", "--project", "Bots", "--title", "chase", "--key", "me/x/chase", "--lane", "chores", "--by", "w/bot")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run("agent", "defer", "me/x/chase", "--until", "2027-01-04", "--reason", "no reply yet", "--by", "w/bot")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = json.loads(run("show", "me/x/chase", "--json").stdout)
        self.assertEqual(t["waiting_on"], "date 2027-01-04 (bot does this)")


    # ---- time zone: call windows, quiet hours and the budget week are read in the user's zone, never a built-in one
    def test_timezone_from_setting(self):
        from datetime import datetime, timezone
        from ftask import alerts, store as st
        self.write({"timezone": "America/New_York"})
        self.assertEqual(settings.tz_name(), "America/New_York")
        self.assertEqual(settings.public()["timezone"], "America/New_York")
        # Monday 03:00 UTC is still Sunday evening in New York: the week began the Monday before
        start, end = st.week_bounds(datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(start.date().isoformat(), "2026-11-30")
        self.assertEqual(str(start.tzinfo), "America/New_York")
        # 23:30 UTC is 18:30 in New York: outside 22:00-07:00 quiet hours there
        self.assertIsNone(alerts.deliver_at(datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc), "22:00-07:00"))

    def test_timezone_env_wins_and_bad_name_is_utc(self):
        self.write({"timezone": "America/New_York"})
        os.environ["FTASK_TIMEZONE"] = "Asia/Tokyo"
        self.assertEqual(settings.tz_name(), "Asia/Tokyo")
        os.environ["FTASK_TIMEZONE"] = "Not/AZone"
        self.assertEqual(settings.tz_name(), "UTC")

    def test_timezone_default_is_the_machine(self):
        with mock.patch.object(settings, "_system_zone", return_value="Australia/Sydney"):
            settings._cache.update(key=None, value=None)
            self.assertEqual(settings.tz_name(), "Australia/Sydney")
        os.environ["TZ"] = "Europe/Paris"
        self.assertEqual(settings._system_zone(), "Europe/Paris")

class PushHookTests(unittest.TestCase):
    """docs/hooks/on-any.push.example delivers through the user's own command, never a built-in tool."""

    def load(self):
        path = ROOT / "docs" / "hooks" / "on-any.push.example"
        spec = importlib.util.spec_from_file_location("push_hook", path, loader=SourceFileLoader("push_hook", str(path)))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_push_command_gets_owner_fields_and_text(self):
        import tempfile
        mod = self.load()
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out"
            cmd = f'{sys.executable} -c "import sys; open(sys.argv[2], \'w\').write(sys.argv[1])" {{pane}}:{{text}} {out}'
            with mock.patch.dict(os.environ, {"FTASK_PUSH_CMD": cmd}):
                self.assertTrue(mod.push({"pane": "%3"}, "hello; rm -rf /"))
                self.assertEqual(out.read_text(), "%3:hello; rm -rf /")     # one argument, never a shell
                self.assertFalse(mod.push({}, "x"))                        # owner has no pane: inbox instead
            with mock.patch.dict(os.environ, {"FTASK_PUSH_CMD": ""}):
                self.assertFalse(mod.push({"pane": "%3"}, "x"))
        if not WINDOWS:
            self.assertTrue(os.stat(ROOT / "docs" / "hooks" / "on-any.push.example").st_mode & stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
