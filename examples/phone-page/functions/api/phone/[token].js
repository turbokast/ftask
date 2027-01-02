// The mailbox between a phone and an ftask board that runs on somebody's own computer (ftask/alerts.py, Phone.collect).
//
// A board cannot be reached from a phone, and a phone's browser allows alerts only on a page with https. So the board shows a code
// with the address of /phone/<token>.<key>/ (functions/phone/[id]/). There the browser is given an address at its maker's alert
// service, and the page leaves it here under <token> (POST). The board asks for it every few seconds (GET), and takes it away when
// it has it (DELETE). Only the board can: <token> is the start of the SHA-256 of a secret that never leaves it, and it sends that.
//
// What is kept: that address, what kind of device it is and a random number for this try, until the board has fetched it and for half an hour at most: it can be
// fetched for KEEP seconds, and what is older is deleted every five minutes by the worker in sweep/ (and here, once a minute while phones post).
// Nothing can be sent to the address from here: the alert service takes a message only when it is signed with the board's key, and
// that key is on the board's computer alone.
// The network address of whoever posts is used only inside a hash that counts tries in this hour; it is never stored.
// A network that has used up its tries costs one look at its own count, and then nothing in the
// running copy of this function that saw it: the rest of the database work comes after the limit. Each copy counts all the waiting addresses once a minute.

const SERVICES = /^(fcm\.googleapis\.com|([a-z0-9-]+\.)*push\.services\.mozilla\.com|([a-z0-9-]+\.)*push\.apple\.com|([a-z0-9-]+\.)+notify\.windows\.com)$/;
const KINDS = ["android", "iphone", "ipad", "computer"];
const TOKEN = /^[A-Za-z0-9_-]{32}$/;
const KEEP = 1500;      // seconds an address waits for its board: with the sweep every five minutes, gone within half an hour
const MOST_BYTES = 2048;
const TRIES = 30;       // addresses one network may leave in an hour
const MOST = 20000;     // addresses waiting at once, all in all, or a few more (see `waiting`): more than that is not real use

// Networks refused in this hour, as this copy of the function has seen them: they are answered without asking the database.
let refused = new Set(), refusedIn = 0;
const REMEMBER = 10000;
// How many addresses wait, all in all: counting reads every one of them, so each copy counts once a minute and adds its own in between.
let waiting = 0, countAgain = 0;

const none = (status) => new Response(null, { status, headers: { "cache-control": "no-store" } });

async function sha(text) {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return btoa(String.fromCharCode(...d)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// Only the board that made the code knows what its name was made from.
async function theirs(request, token) {
  const m = /^Bearer ([A-Za-z0-9_-]{20,100})$/.exec(request.headers.get("authorization") || "");
  return !!m && (await sha(m[1])).slice(0, 32) === token;
}

// The body, when it is no longer than this; null otherwise. Read piece by piece, so that a long one is not held here first.
async function small(request, most) {
  if (!request.body) return "";
  const reader = request.body.getReader(), parts = [];
  let n = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    n += value.byteLength;
    if (n > most) { try { await reader.cancel(); } catch { /* it is not read on either way */ } return null; }
    parts.push(value);
  }
  const all = new Uint8Array(n);
  let at = 0;
  for (const part of parts) { all.set(part, at); at += part.byteLength; }
  try { return new TextDecoder("utf-8", { fatal: true }).decode(all); } catch { return ""; }
}

// Whose tries are counted together. An IPv6 customer has at least 2^64 addresses of their own (a /64), so there it is the first half that counts.
function network(ip) {
  if (!ip.includes(":") || ip.includes(".")) return ip;
  const [start, end] = ip.toLowerCase().split("::"), a = start ? start.split(":") : [], b = end ? end.split(":") : [];
  const all = end === undefined ? a : [...a, ...Array(Math.max(0, 8 - a.length - b.length)).fill("0"), ...b];
  return all.slice(0, 4).map((part) => part.replace(/^0+(?=.)/, "")).join(":") + "::/64";
}

export function address(endpoint) {
  let u = null;
  try { u = typeof endpoint === "string" && endpoint.length <= 1500 && /^[!-~]+$/.test(endpoint) ? new URL(endpoint) : null; } catch { /* stays null */ }
  return !!u && u.protocol === "https:" && !u.username && !u.password && !u.port && !u.hash && SERVICES.test(u.host) && endpoint.startsWith("https://" + u.host + "/");
}

export async function onRequestPost({ request, env, params }) {
  const token = String(params.token), url = new URL(request.url), now = Math.floor(Date.now() / 1000);
  if (!TOKEN.test(token)) return none(404);
  let from = null;
  try { from = new URL(request.headers.get("origin") || "").host; } catch { /* stays null */ }
  if (from !== url.host) return none(403);      // only the page itself leaves an address here
  if (Number(request.headers.get("content-length") || 0) > MOST_BYTES) return none(413);
  const text = await small(request, MOST_BYTES);
  if (text === null) return none(413);
  let j = null;
  try { j = JSON.parse(text); } catch { /* stays null */ }
  if (!j || typeof j !== "object" || !address(j.endpoint)) return none(422);
  const body = JSON.stringify({ endpoint: j.endpoint, kind: KINDS.includes(j.kind) ? j.kind : "",
    n: crypto.randomUUID() });      // new each time: how the board tells another press of the button from what it has refused

  const hour = Math.floor(now / 3600);
  const who = await sha("phone|" + hour + "|" + network(request.headers.get("cf-connecting-ip") || ""));
  if (refusedIn !== hour) { refused = new Set(); refusedIn = hour; }
  if (refused.has(who)) return none(429);
  const db = env.PAIR;
  // counts this try, unless they are used up: then nothing is written and no row comes back
  const tried = await db.prepare("INSERT INTO phone_rate (who, n, until) VALUES (?, 1, ?) ON CONFLICT (who) DO UPDATE SET n = n + 1 WHERE n < ? RETURNING n")
    .bind(who, (hour + 1) * 3600, TRIES).all();
  if (!tried.results.length) {
    if (refused.size < REMEMBER) refused.add(who);
    return none(429);
  }
  if (now >= countAgain) {
    countAgain = now + 60;      // before the answer is there: many at once count once
    try {
      const [, , all] = await db.batch([
        db.prepare("DELETE FROM phone WHERE until <= ?").bind(now),
        db.prepare("DELETE FROM phone_rate WHERE until <= ?").bind(now),
        db.prepare("SELECT COUNT(*) AS n FROM phone"),
      ]);
      waiting = all.results[0].n;
    } catch (e) { countAgain = 0; throw e; }
  }
  if (waiting >= MOST) return none(503);
  waiting++;
  // the newest try counts: a phone whose first address the board could not use presses the button again
  await db.prepare("INSERT INTO phone (token, body, until) VALUES (?, ?, ?) ON CONFLICT (token) DO UPDATE SET body = excluded.body, until = excluded.until")
    .bind(token, body, now + KEEP).run();
  return none(204);
}

export async function onRequestGet({ request, env, params }) {
  const token = String(params.token);
  if (!TOKEN.test(token) || !(await theirs(request, token))) return none(404);
  const row = await env.PAIR.prepare("SELECT body FROM phone WHERE token = ? AND until > ?").bind(token, Math.floor(Date.now() / 1000)).first();
  if (!row) return none(404);
  return new Response(row.body, { status: 200, headers: { "content-type": "application/json", "cache-control": "no-store" } });
}

export async function onRequestDelete({ request, env, params }) {
  const token = String(params.token);
  if (!TOKEN.test(token) || !(await theirs(request, token))) return none(404);
  await env.PAIR.prepare("DELETE FROM phone WHERE token = ?").bind(token).run();
  return none(204);
}

export async function onRequest() {
  return new Response("Method not allowed", { status: 405, headers: { allow: "GET, POST, DELETE", "cache-control": "no-store" } });
}
