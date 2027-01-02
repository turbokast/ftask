"""The mailbox of examples/phone-page run for real (in Node, on an SQLite database in memory that stands in for D1): what a network that
leaves too many addresses costs. Skipped where there is no Node with SQLite built in (22.13 or later)."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "examples" / "phone-page"
NODE = shutil.which("node")
RUN = r"""
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
const [page] = process.argv.slice(-1);
const source = readFileSync(page + "/functions/api/phone/[token].js", "utf8");
let copies = 0;
const copy = () => import("data:text/javascript;base64," + Buffer.from(source + "\n// " + copies++).toString("base64"));   // with nothing remembered yet
const TRIES = Number(/const TRIES = (\d+);/.exec(source)[1]);

async function fresh() {
  const box = await copy();
  const db = new DatabaseSync(":memory:"), asked = [];
  db.exec(readFileSync(page + "/d1/phone.sql", "utf8"));
  const run = (s) => { asked.push(s.sql); return { results: db.prepare(s.sql).all(...s.values) }; };
  const prepare = (sql, values = []) => ({ sql, values, bind: (...v) => prepare(sql, v), run: async () => run({ sql, values }),
    all: async () => run({ sql, values }), first: async () => run({ sql, values }).results[0] ?? null });
  const changes = () => db.prepare("SELECT total_changes() AS n").get().n;
  return { box, db, asked, changes, env: { PAIR: { prepare, batch: async (all) => all.map(run) } } };
}
let made = 0;
async function leave(f, ip, token = String(made++).padStart(32, "t"), end = "x") {
  const r = await f.box.onRequestPost({ env: f.env, params: { token }, request: new Request("https://ftask.dev/api/phone/" + token, { method: "POST",
    headers: { origin: "https://ftask.dev", "cf-connecting-ip": ip }, body: JSON.stringify({ endpoint: "https://fcm.googleapis.com/fcm/send/" + end, kind: "android" }) }) });
  return r.status;
}
const out = { TRIES };
{ // one network, past its tries
  const f = await fresh(), got = [];
  for (let i = 0; i < TRIES; i++) got.push(await leave(f, "192.0.2.1"));
  f.asked.length = 0;
  let before = f.changes();
  out.taken = got; out.first = await leave(f, "192.0.2.1"); out.firstAsked = f.asked.length; out.firstWrote = f.changes() - before;
  f.asked.length = 0; before = f.changes();
  out.later = []; for (let i = 0; i < 50; i++) out.later.push(await leave(f, "192.0.2.1"));
  out.laterAsked = f.asked.length; out.laterWrote = f.changes() - before;
  out.other = await leave(f, "192.0.2.2");
  // an hour on, the same network may again
  const real = Date.now; Date.now = () => real() + 3600e3;
  out.nextHour = await leave(f, "192.0.2.1"); Date.now = real;
}
{ // one IPv6 network, another address each time
  const f = await fresh(), got = [];
  for (let i = 0; i <= TRIES; i++) got.push(await leave(f, ["2001:db8::", "2001:0DB8:0000:0000:a:b:c:", "2001:db8:0:0:1::"][i % 3] + (i + 1).toString(16)));
  out.six = got; out.sixOther = await leave(f, "2001:db8:0:8::1");
  out.kept = f.db.prepare("SELECT who FROM phone_rate").all().map((r) => r.who);
  out.keys = [...new Set(f.db.prepare("SELECT body FROM phone").all().flatMap((r) => Object.keys(JSON.parse(r.body))))];
}
{ // what is past its time goes when a phone is taken
  const f = await fresh();
  f.db.exec("INSERT INTO phone VALUES ('old', '{}', 1); INSERT INTO phone_rate VALUES ('old', 3, 1)");
  await leave(f, "192.0.2.3");
  out.old = f.db.prepare("SELECT (SELECT COUNT(*) FROM phone WHERE token = 'old') + (SELECT COUNT(*) FROM phone_rate WHERE who = 'old') AS n").get().n;
}
{ // the newest try of one phone counts
  const f = await fresh(), token = "n".repeat(32);
  await leave(f, "192.0.2.4", token, "one"); await leave(f, "192.0.2.4", token, "two");
  out.newest = f.db.prepare("SELECT body FROM phone").all().map((r) => JSON.parse(r.body).endpoint);
}
{ // full, and counted once a minute, not for every phone
  const f = await fresh(), fill = (n) => f.db.exec("WITH RECURSIVE c(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM c WHERE i < " + n + ") INSERT INTO phone SELECT 'w' || i, '{}', 9999999999 FROM c");
  fill(19998);
  const at = await fresh(); await Promise.all([1, 2, 3, 4, 5].map((i) => leave(at, "198.51.100." + i)));
  out.atOnce = at.asked.filter((q) => q.includes("COUNT(*)")).length;
  out.full = []; for (let i = 0; i < 4; i++) out.full.push(await leave(f, "192.0.2." + (10 + i)));
  out.counted = f.asked.filter((q) => q.includes("COUNT(*)")).length;
  f.db.exec("DELETE FROM phone");
  const real = Date.now; Date.now = () => real() + 61e3;
  out.roomAgain = await leave(f, "192.0.2.20"); Date.now = real;
}
console.log(JSON.stringify(out));
"""


def usable():
    return bool(NODE) and subprocess.run([NODE, "-e", "require('node:sqlite')"], capture_output=True, timeout=60).returncode == 0


@unittest.skipUnless(usable(), "needs Node with SQLite built in")
class MailboxLimit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = subprocess.run([NODE, "--input-type=module", "-", str(PAGE)], input=RUN, capture_output=True, text=True, encoding="utf-8", timeout=60)
        if done.returncode:
            raise AssertionError(done.stderr)
        cls.got = json.loads(done.stdout)

    def test_a_network_past_its_tries_is_refused_without_work_in_the_database(self):
        self.assertEqual(self.got["TRIES"], 30)
        self.assertEqual(self.got["taken"], [204] * 30)
        self.assertEqual(self.got["first"], 429)
        self.assertEqual((self.got["firstAsked"], self.got["firstWrote"]), (1, 0))      # one look at its own count, nothing written
        self.assertEqual(self.got["later"], [429] * 50)
        self.assertEqual((self.got["laterAsked"], self.got["laterWrote"]), (0, 0))      # remembered: the database is not asked again

    def test_others_and_the_next_hour_are_not_refused(self):
        self.assertEqual((self.got["other"], self.got["nextHour"]), (204, 204))

    def test_an_ipv6_network_is_one_network_whatever_address_it_uses(self):
        self.assertEqual(self.got["six"], [204] * self.got["TRIES"] + [429])
        self.assertEqual(self.got["sixOther"], 204)

    def test_what_is_past_its_time_goes_when_a_phone_is_taken(self):
        self.assertEqual(self.got["old"], 0)

    def test_no_network_address_is_kept(self):
        self.assertEqual(len(self.got["kept"]), 2)
        for who in self.got["kept"]:
            self.assertRegex(who, r"^[A-Za-z0-9_-]{43}$")                      # a SHA-256, nothing readable
        self.assertEqual(self.got["keys"], ["endpoint", "kind", "n"])

    def test_the_newest_try_counts(self):
        self.assertEqual(self.got["newest"], ["https://fcm.googleapis.com/fcm/send/two"])

    def test_a_full_mailbox_takes_no_more_and_is_counted_once_a_minute(self):
        self.assertEqual((self.got["full"], self.got["counted"], self.got["roomAgain"]), ([204, 204, 503, 503], 1, 204))
        self.assertEqual(self.got["atOnce"], 1)


if __name__ == "__main__":
    unittest.main()
