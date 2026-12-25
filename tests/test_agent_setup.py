"""docs/AGENT-SETUP.md: an agent follows this page with nobody watching, so what it prints has to be what ftask does."""
import re
import shlex
import unittest

from ftask import cli

from helpers import ROOT, WINDOWS, TempDbCase

GUIDE = (ROOT / "docs" / "AGENT-SETUP.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")


def blocks(lang):
    return [m[2] for m in re.finditer(r"(?ms)^```(\w*)\n(.*?)^```$", GUIDE) if m[1] == lang]


def flat(text):
    return " ".join(text.replace(">", " ").split())


class GuideTests(TempDbCase):
    def first_task(self):
        line = next(c for b in blocks("sh") for c in b.splitlines() if c.startswith("ftask add "))
        self.assertNotIn("\\", line)        # one line: PowerShell has no backslash at the end of a line
        return shlex.split(line)[1:]

    def test_the_first_task_is_added_as_printed_and_the_wait_and_the_checks_behave_as_the_page_says(self):
        self.ftask(*self.first_task(), check=0)
        shown = self.ftask("show", "ftask/setup-check", check=0).stdout
        self.assertIn("[open]", shown.splitlines()[0])
        self.assertIn("Check that your board works", shown)
        self.assertIn("Check that your board works", GUIDE.split("Use these words", 1)[1])     # the name the human is told to look for
        p = self.ftask("wait", "ftask/setup-check", "--for", "done", "--timeout", "1")
        self.assertEqual(p.returncode, 124)
        self.assertRegex(p.stdout + p.stderr, r"cursor: \d+")
        self.ftask(*self.first_task(), check=0)                                               # followed a second time: the same task
        self.assertEqual(self.ftask("list", "--status", "all", check=0).stdout.count("Check that your board works"), 1)
        self.ftask("done", "ftask/setup-check", check=0)
        self.assertEqual(self.ftask("wait", "ftask/setup-check", "--for", "done", "--timeout", "5").returncode, 0)
        self.assertIn("[done]", self.ftask("show", "ftask/setup-check", check=0).stdout.splitlines()[0])
        self.ftask("handled", "ftask/setup-check", "Set-up finished", check=0)

    def test_every_ftask_command_on_the_page_exists(self):
        known = set(cli.build_parser()._subparsers._group_actions[0].choices)
        used = set(re.findall(r"`ftask ([a-z]+)", GUIDE)) | {c.split()[1] for b in blocks("sh") for c in b.splitlines() if c.startswith("ftask ")}
        self.assertGreaterEqual(len(used), 8)
        self.assertEqual(used - known, set())

    def test_the_snippet_heading_the_page_looks_for_is_the_one_the_snippet_has(self):
        self.assertTrue(self.ftask("snippet", check=0).stdout.startswith("## Tasks for the human"))
        self.assertIn("begins `Tasks for the human`", GUIDE)

    def test_the_readme_hands_over_the_same_words_and_its_agent_lines_are_on_the_page(self):
        ask = re.search(r"Set up ftask on this computer for me\..*?yourself\.", flat(GUIDE))[0]
        self.assertIn("https://ftask.dev/agent-setup.md", ask)
        self.assertIn(ask, flat(README))
        for line in re.findall(r"`((?:codex|agy|opencode|copilot) mcp add [^`]+)`", README.split("## Set up your agent", 1)[1].split("###", 1)[0]):
            self.assertIn(line, GUIDE)

    @unittest.skipIf(WINDOWS, "the board's own tests cover the address there")
    def test_the_board_answers_the_check_as_printed(self):
        import http.client
        import threading
        from ftask import server
        srv = server.make_server(self.db, "127.0.0.1", 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request("GET", "/api/session")
        body = conn.getresponse().read().decode()
        conn.close()
        self.assertRegex(body, r'^\{"signed_in": false, "passphrase_set": (true|false)\}$')
        self.assertIn('{"signed_in": false, "passphrase_set": false}', GUIDE)


if __name__ == "__main__":
    unittest.main()
