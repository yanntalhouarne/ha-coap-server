// The fleet manager's service worker (served at /sw.js, for the whole app). It shows the phone
// notifications the app pushes (push.py), opens the right page when one is tapped, does what a
// button under one says (Water now, Snooze 1 day, Dismiss) without opening the app, and, when the
// app can't be reached (a phone away from home, say), shows a page that says so rather than the
// browser's error. It keeps no copy of the app: each page always comes from the app itself.

const OFFLINE_PAGE = `<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>ha-coap</title>
<style>body{font-family:system-ui,sans-serif;background:#1a1b26;color:#c0caf5;margin:0;padding:2rem 1.25rem;line-height:1.5}
h1{font-size:1.25rem;margin:0 0 .75rem}p{color:#a9b1d6;margin:0 0 1rem}button{font:inherit;padding:.5rem 1rem;border-radius:.4rem;
border:1px solid #18bcf2;background:transparent;color:#18bcf2}</style>
<h1>The fleet manager can't be reached</h1>
<p>This device isn't on the home network or ZeroTier now, or the app's computer is off.</p>
<button onclick="location.reload()">Try again</button></html>`;

const ICON = '/static/icons/app-192.png';
const BADGE = '/static/icons/badge-96.png';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('fetch', (event) => {
  if (event.request.mode !== 'navigate') return;  // everything else goes to the app as usual
  event.respondWith(fetch(event.request).catch(() =>
    new Response(OFFLINE_PAGE, { headers: { 'Content-Type': 'text/html; charset=utf-8' } })));
});

self.addEventListener('push', (event) => {
  let message = {};
  try {
    message = event.data ? event.data.json() : {};
  } catch (error) {
    message = { body: event.data ? event.data.text() : '' };
  }
  // A phone shows every push (iPhones stop sending them to a page that doesn't)
  event.waitUntil(self.registration.showNotification(message.title || 'ha-coap', {
    body: message.body || 'Something needs attention',
    tag: message.tag || undefined,
    renotify: Boolean(message.tag),
    icon: ICON,
    badge: BADGE,
    actions: Array.isArray(message.actions) ? message.actions : [],
    data: { url: message.url || '/', alert: message.alert_id ?? null },
  }));
});

// A button under a notification: the app does it (with this phone's sign-in), and says so in place
// of the notification when there's something to say. If it can't (signed out, the app out of
// reach), a notification says why; tapping that one opens the page.
const DOING = { water: 'water it', snooze: 'snooze it', dismiss: 'dismiss it' };

async function act(notification, action) {
  const { url, alert } = notification.data || {};
  const shown = { tag: notification.tag || undefined, icon: ICON, badge: BADGE, data: { url } };
  let why;
  try {
    const response = await fetch(`/api/alerts/${encodeURIComponent(alert)}/${action}`, {
      method: 'POST', credentials: 'same-origin', headers: { 'X-HACoap': '1', 'Content-Type': 'application/json' }, body: '{}' });
    const answer = await response.json().catch(() => ({}));
    if (response.ok) {
      if (answer.text) await self.registration.showNotification(answer.text, { ...shown, silent: true });
      return;
    }
    why = typeof answer.detail === 'string' ? answer.detail
      : [401, 403].includes(response.status) ? 'This device isn’t signed in to the app' : `The app answered ${response.status}`;
  } catch (error) {
    why = 'The app can’t be reached from here';
  }
  await self.registration.showNotification(`Couldn’t ${DOING[action] || 'do it'}`, { ...shown, body: `${why}. Tap to open the app.` });
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  if (event.action && DOING[event.action] && event.notification.data && event.notification.data.alert != null) {
    event.waitUntil(act(event.notification, event.action));
    return;
  }
  const url = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of windows) {
      if (new URL(client.url).origin !== self.location.origin) continue;
      await client.focus();
      if ('navigate' in client) return client.navigate(url).catch(() => client.postMessage({ type: 'open', url }));
      return client.postMessage({ type: 'open', url });
    }
    return self.clients.openWindow(url);
  })());
});
