"""What `pip install` gets: every data file in ftask/ is declared in pyproject.toml, or the installed board lacks it."""
import fnmatch
import json
import re
import unittest

from helpers import ROOT


class PackageDataTests(unittest.TestCase):
    def test_every_data_file_is_packaged(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        block = text.split("[tool.setuptools.package-data]", 1)[1]
        patterns = re.findall(r'"([^"]+)"', re.search(r"ftask = \[(.*?)\]", block, re.S).group(1))
        pkg = ROOT / "ftask"
        files = [p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file() and p.suffix not in (".py", ".pyc")]
        self.assertIn("theme.css", files)
        self.assertEqual([f for f in files if not any(fnmatch.fnmatch(f, p) for p in patterns)], [])

    def test_the_versions_agree(self):
        import ftask
        self.assertIn(f'version = "{ftask.__version__}"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))      # the MCP registry entry
        self.assertEqual({server["version"], server["packages"][0]["version"]}, {ftask.__version__})
        self.assertIn(f"<!-- mcp-name: {server['name']} -->", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_the_source_package_leaves_the_tests_out(self):
        # setuptools adds tests/test*.py by itself, without helpers.py and the other files they need: they could not run
        self.assertIn("prune tests", (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines())


if __name__ == "__main__":
    unittest.main()
