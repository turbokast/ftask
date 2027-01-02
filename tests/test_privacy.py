"""Guard: nothing private to the maintainers may ship in this repository.

The private words themselves are not here: FTASK_PRIVATE_WORDS names a file outside the repository, {"sha256": [...], "patterns": [...]}: the
hash of each word in lower case, and regular expressions. Every word in every text file is hashed and compared. Without the file only the general checks run
(home folder paths, e-mail addresses, dated notes).
"""
import hashlib
import json
import os
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_WORDS = os.environ.get("FTASK_PRIVATE_WORDS")
_LIST = json.loads(Path(_WORDS).read_text(encoding="utf-8")) if _WORDS else {}
PRIVATE, PATTERNS = set(_LIST.get("sha256", ())), [re.compile(p, re.I) for p in _LIST.get("patterns", ())]
PUBLISHER = "5708ada349f6d2cf2adee6c30aa0203d6761a42d067b3dab7be1fbf825b3fa74"  # allowed only in these files
PUBLISHER_FILES = {"LICENSE", "pyproject.toml", "README.md", "site/index.html", "docs/BUSINESS.md", "docs/LAUNCH.md", "CHANGELOG.md", "server.json",
                   "docs/REFERENCE.md", "docs/EXTEND.md", "docs/AGENT-SETUP.md", "vault/README.md", "vault/ftask_vault/logins.py",
                   "vault/pyproject.toml", "vault/ftask_vault/systemd/ftask-vault.service", "examples/phone-page/public/phone/index.html"}
SKIP_DIRS = {".pytest_cache", ".git", "__pycache__", "build", "dist", ".venv", "node_modules", "ftask.egg-info"}
HOME_PATH = re.compile(r"(?:/home/|/Users/)(?!you\b|user\b|name\b|me\b|\$)[A-Za-z0-9_.-]+")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?!example\.(?:com|org)\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def text_files():
    for p in sorted(ROOT.rglob("*")):
        if p.is_file() and not (set(p.relative_to(ROOT).parts) & SKIP_DIRS) and not p.suffix in {".pyc", ".gif", ".png", ".db"}:
            try:
                yield p.relative_to(ROOT).as_posix(), p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue


class PrivacyTests(unittest.TestCase):
    def test_no_private_names_paths_or_emails(self):
        bad = []
        for name, text in text_files():
            if name == "ftask/ui.html":      # the plugin's public address, in the line that connects Claude Code: the name stands nowhere else in the page
                text = re.sub(r"\b[a-z]+/ftask-plugin\b", "", text, count=1)
            for tok in set(re.findall(r"[a-z0-9]+", re.sub(r"\\[nrt]", " ", text).lower())):   # "\nName" in a literal
                h = hashlib.sha256(tok.encode()).hexdigest()
                if h in PRIVATE or (h == PUBLISHER and name not in PUBLISHER_FILES):
                    bad.append(f"{name}: private word (sha256 {h[:8]})")
            for m in (m for rx in PATTERNS for m in rx.finditer(text)):
                bad.append(f"{name}: private phrase {m.group(0)!r}")
            if name.startswith(("tests/", "vault/tests/")):   # test fixtures need made-up paths and addresses; private words are still checked
                continue
            for m in HOME_PATH.findall(text):
                bad.append(f"{name}: home path {m!r}")
            for m in EMAIL.findall(text):
                bad.append(f"{name}: e-mail address {m!r}")
        self.assertEqual(bad, [])


    def test_no_dated_decisions_or_board_ids_in_the_package(self):
        """The maintainers' history (who decided what on which day, their board task ids) stays out of the shipped code:
        a comment says what the code does and why, not 'decided on 8 Dec 2026 (abc123)'."""
        dated = re.compile(r"\b\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* 20\d\d\b")
        asks = re.compile(r"\b(?:his|her|their|founder'?s?) (?:ask|choice|rule)\b", re.I)
        bad = [f"{name}: {m.group(0)!r}" for name, text in text_files()
               if name.startswith(("ftask/", "tests/", "vault/")) and not name.startswith("ftask/fonts/") and name != "tests/test_privacy.py"
               for rx in (dated, asks) for m in rx.finditer(text)]
        self.assertEqual(bad, [])

    def test_the_person_is_you_or_the_human_not_the_founder(self):
        """'founder' survives only as the stored actor and file direction ('founder', `founder`, --from-founder, the
        legacy founder-tasks folder, identifiers): never as the word for the person in text, help or the page."""
        allowed = re.compile(r"['\"`]founder['\"`]|--from-founder|founder-tasks|founder-auth|founder_\w+|\w+_founder\b|"
                             r"\bFOUNDER\w*|is_founder_event|direction='founder'|actor='founder'|actor!='founder'|--by founder")
        bad = []
        for name, text in text_files():
            if not name.startswith(("ftask/", "vault/ftask_vault/", "vault/README", "vault/SECURITY")):
                continue
            for i, line in enumerate(text.split("\n"), 1):
                rest = allowed.sub("", line)
                if re.search(r"\bfounders?\b", rest, re.I):
                    bad.append(f"{name}:{i}: {line.strip()[:100]}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
