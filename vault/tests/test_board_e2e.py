"""The Logins page on a real ftask board in a real headless Chrome at phone width: a waiting agent's code request is shown, the human types
the code, and exactly that agent gets it. Skipped without Chrome. FTASK_VAULT_SHOTS=FOLDER keeps screenshots."""
import base64
import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

import helpers
from ftask import auth, server
from ftask import store as st
from ftask_vault import boardpage, vault
from ftask_vault import logins as lg
from test_logins_e2e import CHROME, ChromeCase
from test_logins_encrypt import FakeChip

BOARD_PASS = "correct horse battery staple"
AGENT = ("import sys; from ftask_vault import boardtasks, codereq\n"
         "c = codereq.ask('shop', 60, on_waiting=lambda r: boardtasks.code_needed('shop', r['expires_in']))\n"
         "boardtasks.code_done('shop'); print('agent got', c)")


@unittest.skipUnless(CHROME, "Chrome is not installed")
class LoginsPageTest(ChromeCase):
    def setUp(self):
        super().setUp()
        chip = FakeChip()
        self.db = str(self.tmp / "tasks.db")
        for p in (mock.patch.object(lg, "_seal_new_key", chip.seal), mock.patch.object(lg, "_unseal", chip.unseal),
                  mock.patch.dict(os.environ, {"FTASK_VAULT_CODES": str(self.tmp / "codes"), "FTASK_DB": self.db,
                                               "FTASK_PLUGINS_FILE": str(self.tmp / "plugins.json")}),
                  mock.patch.object(auth, "PATH_OVERRIDE", self.tmp / "auth.json")):
            p.start()
            self.addCleanup(p.stop)
        lg._key_cache.clear()
        self.addCleanup(lg._key_cache.clear)
        auth.store_passphrase(BOARD_PASS)
        lg.encrypt_store()
        lg.save("shop", url="https://shop.example/login", username="ann@example.com", password="E2E-login-pw-3310", note="orders only")
        lg.save("supplier-portal", url="https://portal.supplier.example/", username="ann@example.com", password="E2E-login-pw-3311", totp_key="GEZDGNBVGY3TQOJQ")
        vault.save("acme/api-key", "sk-E2E-secret-5512", note="reports API, read only")
        vault.create("acme/session-key")
        self.assertIn("is on", boardpage.switch(True))
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.base = f"http://localhost:{self.srv.server_address[1]}"

    def shot(self, tab, name):
        if os.environ.get("FTASK_VAULT_SHOTS"):
            data = tab.call("Page.captureScreenshot", format="png", captureBeyondViewport=True)["data"]
            Path(os.environ["FTASK_VAULT_SHOTS"], name + ".png").write_bytes(base64.b64decode(data))

    def test_the_human_types_a_code_for_the_waiting_agent(self):
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        tab.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
        tab.call("Page.navigate", url=self.base + "/")
        self.until(tab, "document.getElementById('signin') && document.getElementById('signin').open")
        self.ev(tab, "document.getElementById('signin-pass').value = %s; document.getElementById('signin-form').requestSubmit(); true" % json.dumps(BOARD_PASS))
        self.until(tab, "!!localStorage.getItem('ftask_session')")
        agent = subprocess.Popen([sys.executable, "-c", AGENT], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(agent.kill)
        task = lambda: next((t for t in st.Store(self.db).snapshot()["tasks"] if t["key"] == "vault/code/shop"), {})
        helpers.eventually(task)
        self.assertEqual(task()["status"], "open")
        tab.call("Page.navigate", url=self.base + "/x/vault")
        self.until(tab, "document.readyState === 'complete' && !!document.querySelector('input[name=code]')")
        self.until(tab, "/^[0-9a-f]{64}$/.test(document.querySelector('input[name=_ftoken]').value)")
        self.shot(tab, "logins")
        text = self.ev(tab, "document.documentElement.outerHTML")
        for hidden in ("E2E-login-pw", "sk-E2E-secret", "GEZDGNBV"):
            self.assertNotIn(hidden, text)
        self.assertLessEqual(self.ev(tab, "document.documentElement.scrollWidth"), 390)   # nothing runs off a phone's screen
        self.ev(tab, "document.querySelector('input[name=code]').value = '12'; document.querySelector('main.v form').requestSubmit(); true")
        self.until(tab, "((document.body || {}).innerText || '').includes('must be 4 to 10 digits')")
        self.assertIsNone(agent.poll())   # a mistyped code leaves the agent waiting
        self.until(tab, "/^[0-9a-f]{64}$/.test((document.querySelector('input[name=_ftoken]') || {}).value)")
        self.ev(tab, "document.querySelector('input[name=code]').value = '482 913'; document.querySelector('main.v form').requestSubmit(); true")
        out, err = agent.communicate(timeout=20)
        self.assertEqual((out.strip(), agent.returncode), ("agent got 482913", 0), err)
        self.until(tab, "((document.body || {}).innerText || '').includes('The agent has the code')")
        self.shot(tab, "sent")
        self.assertFalse(self.ev(tab, "!!document.querySelector('input[name=code]')"))
        helpers.eventually(lambda: task()["status"] == "done")
        self.assertNotIn("482913", json.dumps(st.Store(self.db).task_events(task()["id"])))


if __name__ == "__main__":
    unittest.main()
