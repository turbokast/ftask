"""How a link signs in: files, /x/ pages, their pictures and a step's link are opened by the browser itself, which cannot add the
page's session header. Up to 0.7 a read-only cookie did that, but browsers send a `localhost` cookie to every port, so another program's
page on this computer, opened in the same browser, received it and could replay it.

Now the board's service worker (SW_JS, served at /sw.js) holds the session's read-only link token and adds it as the header
X-Ftask-Link to exactly those reads. A service worker, its storage and its messages belong to one scheme, host AND port, so no other
server ever sees the token. The page gives it the token (LINK_JS) at sign-in and whenever the tab comes back to the front.

A browser that opens a link without it (a hard reload, a first visit, a token whose session ended) gets GATE: a small page that takes
this browser's session, gives the worker its token and loads the link again. When nobody is signed in it goes on to the board, which
asks for the sign-in and then opens the link (ui.html, WANT). Service workers need `localhost` or https: elsewhere, and in a
browser that has none, the board itself works and the gate says why the link does not open.

The worker answers GETs only. A form post is never touched: re-sent by the worker it would carry the board's own Origin, whoever
made it, and the Origin check is one of the gates. A post is signed in by its form token (server._form_owner)."""
from __future__ import annotations

SW_CSP = "default-src 'none'; connect-src 'self'"

SW_JS = r"""'use strict';
// The board's link worker (ftask/links.py): adds the read-only link token to the reads a page cannot add a header to.
const LINK = /^\/(?:x\/.*|api\/files\/\d+\/(?:view|download)|api\/tasks\/[^\/]+\/go\/\d+)$/;
let link = null;                                          // null: not read from the store yet
const store = (mode, run) => new Promise((done, fail) => {
  const o = indexedDB.open('ftask-link', 1);
  o.onupgradeneeded = () => o.result.createObjectStore('s');
  o.onerror = () => fail(o.error);
  o.onsuccess = () => { const db = o.result, t = db.transaction('s', mode), q = run(t.objectStore('s'));
    t.oncomplete = () => { db.close(); done(q.result); }; t.onabort = t.onerror = () => { db.close(); fail(t.error); }; };
});
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('message', e => {                   // only pages of this exact address and port can post here
  if (!e.data || typeof e.data.link !== 'string') return;
  link = e.data.link;
  e.waitUntil((async () => {
    try { await store('readwrite', s => s.put(link, 'link')); } catch (err) { /* memory still has it */ }
    await self.clients.claim();                           // also a page that was hard-reloaded past the worker
    if (e.ports[0]) e.ports[0].postMessage(true);
  })());
});
self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || u.origin !== self.location.origin || !LINK.test(u.pathname)) return;
  e.respondWith((async () => {
    if (link === null) { let had = ''; try { had = await store('readonly', s => s.get('link')) || ''; } catch (err) { /* none */ }
      if (link === null) link = had; }
    const h = new Headers(r.headers);
    h.set('X-Ftask-Link', link);
    // same-origin: the token can never follow a redirect to another site; a page's own redirect is handed to the browser unread
    return fetch(u.href, { headers: h, mode: 'same-origin', credentials: 'same-origin', cache: 'no-store', redirect: r.redirect, signal: r.signal });
  })());
});
"""

# giveLink(session): true once the worker holds this session's link token and answers for this page. false: not signed in, or a
# browser without service workers. Never throws and never takes longer than a few seconds; giveLink.slow says that the board
# did not answer the last one in time, so nobody is told that their browser is at fault when it is the board that is slow, or the other way round.
LINK_JS = r"""
async function giveLink(session) {
  const sw = navigator.serviceWorker, late = new Promise(r => setTimeout(r, 6000, 'late'));
  let answered = false;
  giveLink.slow = false;
  if (!sw || !session) return false;
  const got = await Promise.race([late, (async () => { try {
    const s = await (await fetch('/api/session', { cache: 'no-store', headers: { 'X-Ftask-Session': session } })).json();
    if (!s.signed_in || !s.link) return false;
    const reg = sw.register('/sw.js', { updateViaCache: 'none' });      // also looks for a newer worker; nothing waits for that
    if (sw.controller) reg.catch(() => {}); else await reg;             // a first visit: the worker's script comes from the board too
    answered = true;                                                    // what is left is the browser's own work
    const active = sw.controller || (await sw.ready).active, ch = new MessageChannel();
    const taken = sw.controller ? true : new Promise(r => sw.addEventListener('controllerchange', () => r(true), { once: true }));
    await new Promise(r => { ch.port1.onmessage = r; active.postMessage({ link: s.link }, [ch.port2]); });
    return await taken;
  } catch (e) { return false; } })()]);
  giveLink.slow = got === 'late' && !answered;
  return got === true;
}
"""

GATE_TITLE = "Sign in first"
GATE_BODY = """<div id="opening" hidden><h1>Opening&hellip;</h1></div>
<div id="signin"><h1>Sign in first</h1><p id="why">The board asks you to sign in, then opens this page.</p>
<p><a id="go" href="/">Go to the board</a></p></div>"""

GATE_JS = r"""(async () => {
  const $ = id => document.getElementById(id), TRIED = 'ftask_gate';
  const get = (s, k) => { try { return s.getItem(k) || ''; } catch (e) { return ''; } };
  const set = v => { try { sessionStorage.setItem(TRIED, v); } catch (e) {} };
  const title = () => { document.title = document.querySelector('div:not([hidden]) > h1').textContent; };      // the tab says what the page says
  const show = opening => { $('opening').hidden = !opening; $('signin').hidden = opening; title(); };
  const here = location.pathname + location.search + location.hash, isFile = /^\/api\/files\/\d+\/download$/.test(location.pathname);
  const board = here.length < 2000 ? '/?next=' + encodeURIComponent(here) : '/';
  const stuck = () => { $('signin').querySelector('h1').textContent = 'This link did not open';
    $('why').textContent = window.isSecureContext
      ? 'This browser did not let the board open the link. Use a normal window (not a private one) of an up-to-date browser, then try the link again.'
      : 'Pages and files of the board open only at http://localhost or at an https address. The board itself works here.';
    $('go').href = '/'; show(false); };
  const slow = () => { $('signin').querySelector('h1').textContent = 'This link did not open yet';
    $('why').textContent = 'The board is slow to answer. Try again in a moment.';
    $('go').textContent = 'Try again'; $('go').href = here; $('go').onclick = e => { e.preventDefault(); location.reload(); }; show(false); };
  $('go').href = board; show(true);
  let mine = ''; try { mine = localStorage.getItem('ftask_session') || ''; } catch (e) {}      // as ui.html keeps it
  if (await giveLink(mine)) {
    // back here again and again, each time soon after the last try: never go round (a few hard reloads in a row are fine)
    const [at, when, n] = get(sessionStorage, TRIED).split(' '), again = at === location.pathname && Date.now() - when < 30000 ? +n + 1 : 1;
    if (again > 4) { set(''); return stuck(); }
    set([location.pathname, Date.now(), again].join(' '));
    location.reload();
    if (isFile) setTimeout(() => { $('opening').innerHTML = '<h1>Your file is downloading</h1><p>You can close this tab.</p>'; title(); }, 2500);   // a download leaves this page standing
    return;
  }
  if (giveLink.slow) return slow();
  let live = false;
  if (mine) try { live = (await (await fetch('/api/session', { cache: 'no-store', headers: { 'X-Ftask-Session': mine } })).json()).signed_in; } catch (e) { return show(false); }   // no answer: the link stands there
  live ? stuck() : location.replace(board);
})();"""
