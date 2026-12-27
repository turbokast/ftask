// The worker of /phone/<token>.<key>/ (page.js): it shows a notification when the board that the phone was connected to sends a message.
// The message is empty (ftask/push.py), so what shows is a fixed sentence, another for the first one: nobody on the way learns anything but that there is news.
// It always shows something: a browser that gets a message and shows nothing takes the permission away.
'use strict';
const marks = () => caches.open('ftask-first'), at = name => new URL(name, self.registration.scope).href, icon = '/phone/icon-192.png';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('push', e => e.waitUntil((async () => {
  let first = false;
  try {                                   // page.js left a mark when the alerts were turned on: this one is the first
    const m = await marks();
    first = !!(await m.match(at('first')));
  } catch (err) {}
  await self.registration.showNotification('ftask', {
    body: first ? 'Alerts from your ftask board work here.' : 'There is something for you on your board.', icon, tag: 'ftask', renotify: true });
  try {                                   // it was shown: the page says that alerts arrive here
    const m = await marks();
    await m.put(at('on'), new Response('1'));
    await m.delete(at('first'));
  } catch (err) {}
})()));
// The browser gave the page another address: the board knows only the old one, and cannot be told from here. Say so, once.
self.addEventListener('pushsubscriptionchange', e => e.waitUntil((async () => {
  try { await (await marks()).delete(at('on')); } catch (err) {}
  try {
    await self.registration.showNotification('ftask', {
      body: 'This device no longer gets alerts from your ftask board. Scan a new code on your board to connect it again.', icon, tag: 'ftask-lost' });
  } catch (err) {}
})()));
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: 'window' }).then(all => {
    const open = all.find(c => c.url.startsWith(self.registration.scope));
    return open ? open.focus() : self.clients.openWindow(self.registration.scope);
  }));
});
