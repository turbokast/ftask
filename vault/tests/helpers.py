"""Puts this checkout's ftask and ftask_vault on the path, and keeps every test away from a real broker, board, store and code folder."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

VAULT = Path(__file__).resolve().parent.parent
ROOT = VAULT
sys.path[:0] = [str(VAULT), str(VAULT.parent), str(VAULT.parent / "tests")]
_safe = tempfile.mkdtemp(prefix="ftask-vault-tests-")
os.environ["PYTHONPATH"] = os.pathsep.join([str(VAULT), str(VAULT.parent)])
os.environ["FTASK_VAULT_SOCKET"] = "off"
os.environ["FTASK_VAULT_DIR"] = os.path.join(_safe, "store")
os.environ["FTASK_VAULT_CODES"] = os.path.join(_safe, "codes")
os.environ["FTASK_DB"] = os.path.join(_safe, "tasks.db")
os.environ["FTASK_HOOKS_DIR"] = os.path.join(_safe, "hooks")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_safe, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_safe, "data")


def eventually(fn, timeout=10.0, interval=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError("condition not met within %.1fs" % timeout)


# file modes, FIFOs, Unix sockets and shell scripts; test_windows.py checks what takes their place on Windows
linux_only = unittest.skipIf(os.name == "nt", "how Linux does it; test_windows.py has the Windows side")
