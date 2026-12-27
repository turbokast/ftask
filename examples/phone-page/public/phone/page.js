// The page a phone opens from the code on an ftask board (functions/phone/[id]/index.js): it asks the browser for an address at its
// maker's alert service, made for that board's key alone, and leaves the address where the board fetches it (/api/phone/<token>).
// Nothing is kept here but two marks in this browser: that the next alert is the first one (sw.js then says that alerts work), and
// that an alert was shown (sw.js sets it). Until then this page says it is waiting. Whether the board has written this phone down, only
// the board can say: the first alert comes a moment before that, so the page sends its human there to look.
'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const m = /^\/phone\/([A-Za-z0-9_-]{32})\.([A-Za-z0-9_-]{87})\/$/.exec(location.pathname);
  const ua = navigator.userAgent;
  const apple = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const alone = navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
  const kind = /iPhone|iPod/.test(ua) ? 'iphone' : apple ? 'ipad' : /Android/.test(ua) ? 'android' : 'computer';
  const device = kind === 'iphone' || kind === 'android' && /Mobile/.test(ua) ? 'phone' : kind === 'computer' ? 'computer' : 'tablet';
  for (const el of document.querySelectorAll('.dev')) el.textContent = device;
  const show = (id, focus) => { for (const s of document.querySelectorAll('.s')) s.hidden = s.id !== id; if (focus) $(focus).focus(); };
  const no = text => { $('no').textContent = text; show('s-no'); };
  const fail = text => { $('err').textContent = text; $('err').hidden = !text; };
  const keyBytes = s => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const sameKey = (sub, key) => { const k = sub.options && sub.options.applicationServerKey; return !k || String(new Uint8Array(k)) === String(key); };
  let reg = null, key = null, waiting = 0;
  const marks = () => caches.open('ftask-first'), FIRST = location.pathname + 'first', ON = location.pathname + 'on';
  const heard = async () => { try { return !!(await (await marks()).match(ON)); } catch (e) { return false; } };
  const mark = async () => { try { const m = await marks(); await m.delete(ON); await m.put(FIRST, new Response('1')); } catch (e) {} };      // sw.js: the next alert is the first
  // What the page says once the browser has an address: on (an alert was shown), wait, or late (none has come for a while).
  const SAID = {
    on: ['An alert has arrived on this ' + device + '.', 'It works. Your board lists the devices that get alerts: if this one is not there, scan a new code. When an alert comes, open your board to see what is waiting.'],
    wait: ['Waiting for your board\u2026', 'Keep this page open. Your board sends a first alert here as soon as it has this ' + device + '. That takes a few seconds.'],
    late: ['Your board has not answered yet.', 'Check that it still shows the code and that its computer is online. Then press Send to my board again.'],
  };
  function say(what, focus) {
    $('on-said').textContent = SAID[what][0]; $('on-more').textContent = SAID[what][1];
    $('again').hidden = $('again-why').hidden = what === 'on';
    show('s-on', focus ? 'on-said' : null);
  }
  function wait(late) {           // until an alert has come. After a minute and a half, or when the page was opened again, it says "late", and looks on
    const mine = ++waiting, began = Date.now();
    say(late ? 'late' : 'wait', !late);
    const look = async () => {
      const on = await heard();
      if (mine !== waiting) return;
      if (on) return say('on', true);
      if (!late && Date.now() - began > 90000) { late = true; say('late', true); }
      setTimeout(look, late ? 3000 : 1000);
    };
    look();
  }

  async function hand(sub) {      // leave the address for the board
    let r;
    try { r = await fetch('/api/phone/' + m[1], { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ endpoint: sub.endpoint, kind }) }); }
    catch (e) { throw new Error('This page could not reach ' + location.host + '. Check the connection, then press the button again.'); }
    if (r.status === 429) throw new Error('Too many tries from this network. Wait an hour, then press the button again.');
    if (r.status === 422) throw new Error('This browser uses an alert service that ftask does not send to. Try Chrome, Safari, Firefox or Edge.');
    if (!r.ok) throw new Error('This page could not pass this ' + device + ' on to your board. Press the button again in a minute.');
  }

  async function start() {
    if (!m) return no('This address is not complete. Scan the code on your ftask board again.');
    if (apple && !alone) return show('s-home');
    if (!('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window)) {
      return no(apple ? 'Alerts need iOS or iPadOS 16.4 or later. Update this device, then open ftask alerts again.'
        : 'This browser cannot show alerts. Open this page in Chrome, Firefox, Edge or Samsung Internet.');
    }
    if (Notification.permission === 'denied') return no('This browser has been told not to show notifications from ' + location.host + '. Allow them for this site in its settings, then open this page again.');
    key = keyBytes(m[2]);
    // all of this before the button can be pressed: Safari asks for permission only straight from a tap
    await navigator.serviceWorker.register('/phone/sw.js', { scope: location.pathname });
    reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (sub && !sameKey(sub, key)) { await sub.unsubscribe(); sub = null; }
    if (!(sub && Notification.permission === 'granted')) return show('s-ready');
    if (await heard()) say('on'); else wait(true);      // an address alone does not say that the board has it
  }

  $('go').addEventListener('click', async () => {
    const b = $('go');
    if (b.disabled || !reg) return;
    const asked = reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });      // first of all: see above
    b.disabled = true; b.textContent = 'Turning on\u2026'; fail('');
    try {
      let sub;
      try { sub = await asked; } catch (e) {
        throw new Error(Notification.permission === 'granted' ? 'This browser could not reach its alert service. Check the connection and try again in a minute.'
          : Notification.permission === 'denied' ? 'Notifications are blocked for this page. Allow them for ' + location.host + ' in the browser\u2019s settings, then open this page again.'
          : 'Alerts stay off until you allow notifications. Press the button again and choose Allow.');
      }
      await mark();
      await hand(sub);
      wait();
    } catch (e) { fail(e.message); } finally { b.disabled = false; b.textContent = 'Turn on alerts'; }
  });

  $('again').addEventListener('click', async () => {
    const b = $('again');
    if (b.disabled || !reg) return;
    b.disabled = true; fail('');
    try {
      const sub = await reg.pushManager.getSubscription();
      if (!sub) { waiting++; show('s-ready'); return; }
      if (await heard()) { waiting++; say('on', true); return; }      // it came meanwhile: nothing to send, and the mark stays
      await mark();
      await hand(sub);
      wait();
    } catch (e) { fail(e.message); } finally { b.disabled = false; }
  });

  $('off').addEventListener('click', async () => {
    const b = $('off');
    if (b.disabled || !reg) return;
    b.disabled = true; fail('');
    try {
      const sub = await reg.pushManager.getSubscription();
      if (sub) await sub.unsubscribe();
      waiting++;
      try { const m = await marks(); await m.delete(ON); await m.delete(FIRST); } catch (e) {}
      no('Alerts are off for this ' + device + '. Your board takes it off its list by itself after a while, or press Forget there. To turn them on again, scan a new code on your board.');
      $('no').focus();
    } catch (e) { fail('Alerts could not be turned off here. Try again, or block notifications for ' + location.host + ' in the browser\u2019s settings.'); } finally { b.disabled = false; }
  });

  start().catch(() => no('Alerts could not be set up in this browser. Open this page again to retry.'));
})();
