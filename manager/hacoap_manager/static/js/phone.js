// The app on a phone: the service worker (sw.js), installing the app from its secure address
// (Settings → Other devices), and phone notifications (Settings → Notifications): this device
// subscribes, chooses the kinds of alerts it gets, sends itself a test; every device that gets
// them is listed, to remove one.

import { api, busy, h, linkMode, notify, when } from './core.js';
import { ask } from './dialog.js';

const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const ANDROID = /Android/.test(navigator.userAgent);
const PUSH_FLAG = 'hacoap-push';  // this browser gets phone notifications: the page's own then stay quiet
const standalone = () => window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const canPush = () => window.isSecureContext && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

let registration = null;

export async function registerWorker() {
  if (linkMode() || !window.isSecureContext || !('serviceWorker' in navigator)) return null;
  try {
    registration = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
  } catch (error) {
    registration = null;
  }
  return registration;
}

// A notification tapped while the app is open: the worker asks the page to go there
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.addEventListener('message', (event) => {
    if (event.data && event.data.type === 'open' && typeof event.data.url === 'string') {
      const url = new URL(event.data.url, location.origin);
      if (url.origin === location.origin) location.href = url.href;
    }
  });
}

export function pushOnHere() {
  try {
    return localStorage.getItem(PUSH_FLAG) === '1';
  } catch (error) {
    return false;
  }
}

function setPushFlag(on) {
  try {
    if (on) localStorage.setItem(PUSH_FLAG, '1'); else localStorage.removeItem(PUSH_FLAG);
  } catch (error) { /* only for this visit */ }
}

function keyBytes(text) {
  const base64 = (text + '='.repeat((4 - (text.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
}

// This browser's subscription, and its ID in the app's list (as push.subscription_id works it out)
async function mySubscription() {
  if (!canPush()) return null;
  const reg = registration || await navigator.serviceWorker.getRegistration('/');
  const sub = reg ? await reg.pushManager.getSubscription() : null;
  if (!sub) return null;
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(sub.endpoint));
  const id = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
  return { sub, id };
}

async function subscribe(st) {
  // Asked first, straight from the tap: iPhones only ask from one
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') {
    notify(IOS ? 'Notifications weren\'t allowed: turn them on in the iPhone\'s Settings, Notifications, ha-coap fleet'
      : 'Notifications weren\'t allowed: allow them in the browser\'s settings for this site', 'warning', 10000);
    return;
  }
  const reg = registration || await registerWorker();
  if (!reg) throw new Error('No service worker');
  await navigator.serviceWorker.ready;
  const key = keyBytes(st.public_key);
  let sub = await reg.pushManager.getSubscription();
  const same = sub && sub.options.applicationServerKey
    && new Uint8Array(sub.options.applicationServerKey).every((b, i) => b === key[i]);
  if (sub && !same) { await sub.unsubscribe(); sub = null; }  // made for another app's key (its data folder was reset)
  if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
  const defaults = st.groups.filter((g) => g.default).map((g) => g.group);
  await api('POST', '/api/push/subscriptions', { subscription: sub.toJSON(), groups: defaults });
  setPushFlag(true);
  notify('This device gets notifications now: try Send a test', 'success');
}

function deviceText(sub) {
  const sent = sub.last_ok ? `last one ${when(sub.last_ok)}` : 'none sent yet';
  return [`${sub.device || 'a device'}${sub.service ? ` (through ${sub.service})` : ''}`,
    h('div', { class: 'text-body-secondary' }, `since ${when(sub.created)}, ${sent}`),
    sub.last_error ? h('div', { class: 'text-warning' }, `Last try failed: ${sub.last_error}`) : null];
}

export async function loadPush() {
  const box = document.getElementById('push-section');
  if (!box || linkMode()) return;
  let st;
  try {
    st = await api('GET', '/api/push', undefined, { quiet: true });
  } catch (error) {
    box.replaceChildren(h('span', { class: 'text-body-secondary' }, 'Not available here.'));
    return;
  }
  const mine = await mySubscription().catch(() => null);
  const entry = mine && st.subscriptions.find((s) => s.id === mine.id);
  setPushFlag(Boolean(entry));
  const parts = [];
  const note = (text, cls = 'text-body-secondary') => h('p', { class: `mb-2 ${cls}` }, text);
  if (!window.isSecureContext) {
    const secure = `https://${location.hostname}:${Number(location.port || 80) + 1}/`;
    parts.push(note(['This page isn\'t on the app\'s secure address. Open ', h('a', { href: secure }, secure),
      ' (Other devices, Install it on a phone, says how to trust it) to get notifications on this device.']));
  } else if (IOS && !standalone()) {
    parts.push(note('On an iPhone, add the app to the Home Screen first (Share, Add to Home Screen), open it from there, '
      + 'and turn notifications on in its Settings.'));
  } else if (!canPush()) {
    parts.push(note('This browser can\'t get push notifications.'));
  } else if (Notification.permission === 'denied') {
    parts.push(note(IOS ? 'Notifications are blocked: turn them on in the iPhone\'s Settings, Notifications, ha-coap fleet.'
      : 'Notifications are blocked for this site: allow them in the browser\'s site settings.', 'text-warning'));
  } else if (!entry) {
    parts.push(h('button', { class: 'btn btn-sm btn-outline-primary mb-2', type: 'button',
      onclick: (e) => busy(e.target, async () => {
        try {
          await subscribe(st);
        } catch (error) {
          notify(`Couldn't turn notifications on: ${error.message}`, 'danger', 10000);
        }
        loadPush();
      }) }, 'Get notifications on this device'));
  }
  if (entry) {
    const chosen = new Set(entry.groups);
    parts.push(h('div', { class: 'push-mine mb-2' },
      h('div', { class: 'mb-1' }, h('b', {}, 'This device gets:')),
      ...st.groups.map((g) => h('div', { class: 'form-check' },
        h('input', { class: 'form-check-input', type: 'checkbox', id: `push-${g.group}`, checked: chosen.has(g.group),
          onchange: async (event) => {
            const groups = st.groups.map((x) => x.group).filter((x) => document.getElementById(`push-${x}`).checked);
            try {
              await api('PUT', `/api/push/subscriptions/${entry.id}`, { groups });
            } catch (error) {
              event.target.checked = !event.target.checked;
            }
          } }),
        h('label', { class: 'form-check-label', for: `push-${g.group}` }, g.label))),
      h('div', { class: 'd-flex flex-wrap gap-2 mt-2' },
        h('button', { class: 'btn btn-sm btn-outline-primary', type: 'button', onclick: (e) => busy(e.target, async () => {
          await api('POST', `/api/push/subscriptions/${entry.id}/test`);
          notify('Sent: it shows up in a few seconds', 'success', 4000);
          loadPush();
        }) }, 'Send a test'),
        h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button', onclick: (e) => busy(e.target, async () => {
          await mine.sub.unsubscribe().catch(() => {});
          await api('DELETE', `/api/push/subscriptions/${entry.id}`).catch(() => {});
          setPushFlag(false);
          loadPush();
        }) }, 'Stop on this device'))));
  }
  const others = st.subscriptions.filter((s) => !entry || s.id !== entry.id);
  if (others.length) {
    parts.push(h('div', { class: 'mb-1' }, h('b', {}, entry ? 'Other devices that get them' : 'Devices that get them')),
      h('ul', { class: 'list-unstyled mb-0' }, others.map((sub) => h('li', { class: 'd-flex align-items-center gap-2 py-1' },
        h('div', { class: 'flex-grow-1' }, ...deviceText(sub),
          h('div', { class: 'text-body-secondary' }, `${sub.groups.length} kind(s) of alerts`)),
        h('button', { class: 'btn btn-sm btn-outline-danger text-nowrap', type: 'button', onclick: async (e) => {
          if (!await ask(`Stop the notifications to ${sub.device || 'this device'}?`, { ok: 'Stop them', danger: true })) return;
          busy(e.target, async () => { await api('DELETE', `/api/push/subscriptions/${sub.id}`); loadPush(); });
        } }, 'Remove')))));
  } else if (!entry && !parts.length) {
    parts.push(note('No device gets them yet.'));
  }
  box.replaceChildren(...parts);
}

// ------------------------------------------------------------------ installing it on a phone

function steps(items) {
  return h('ol', { class: 'mb-2 ps-4' }, items.map((item) => h('li', { class: 'mb-1' }, item)));
}

const code = (text) => h('span', { class: 'access-address' }, text);

// Settings → Other devices: where to install it from, and how to trust the app's certificate
export function renderInstall(st) {
  const box = document.getElementById('remote-install');
  if (!box) return;
  box.classList.toggle('d-none', !st.enabled);
  if (!st.enabled) return;
  if (!st.secure_addresses.length || !st.certificate) {
    box.replaceChildren(h('div', { class: 'form-label mb-1' }, 'Install it on a phone'),
      h('p', { class: 'small text-body-secondary mb-0' }, 'The secure address (HTTPS) isn\'t up yet: it starts within a minute of turning other devices on.'));
    return;
  }
  const plain = st.addresses.map((url) => `${url}ca.crt`);
  const here = window.isSecureContext && location.protocol === 'https:';
  const iphone = steps([
    ['In Safari, open ', ...plain.flatMap((url, i) => [i ? ' or ' : '', code(url)]), ' and allow the download.'],
    'Settings, Profile Downloaded (at the top), Install: it asks for the passcode.',
    ['Settings, General, About, Certificate Trust Settings: turn on ', h('b', {}, st.certificate.name), '.'],
    ['Open ', ...st.secure_addresses.flatMap((url, i) => [i ? ' or ' : '', code(url)]), ' in Safari and sign in.'],
    'Share, Add to Home Screen. Open the app from the Home Screen, then Settings, Notifications: Get notifications on this device.',
  ]);
  const android = steps([
    ['In Chrome, open ', ...plain.flatMap((url, i) => [i ? ' or ' : '', code(url)]), ' to download the certificate. ',
      'Don’t open the file it downloads: Android refuses that (“Can’t install CA certificates”).'],
    'Instead, in Settings, search for "CA certificate" (Pixel: Security and privacy, More security and privacy, Encryption '
      + 'and credentials, Install a certificate, CA certificate; Samsung: Security and privacy, More security settings, '
      + 'Install from device storage, CA certificate), tap Install anyway, and choose ha-coap-fleet-manager.crt in Downloads.',
    ['Open ', ...st.secure_addresses.flatMap((url, i) => [i ? ' or ' : '', code(url)]), ' in Chrome and sign in.'],
    'The menu (⋮), Add to home screen, Install. Open the app, then Settings, Notifications: Get notifications on this device.',
  ]);
  const first = ANDROID ? ['Android', android, 'iPhone', iphone] : ['iPhone', iphone, 'Android', android];
  box.replaceChildren(...[
    h('div', { class: 'form-label mb-1' }, 'Install it on a phone'),
    h('p', { class: 'small text-body-secondary mb-2' }, 'A phone installs the app, and gets its notifications, from its ',
      'secure address. That address uses a certificate the app made for itself: each phone trusts it once. It only ',
      'vouches for addresses on your own networks, never for a website.'),
    here ? h('p', { class: 'small text-success mb-2' }, 'This device is on the secure address already.') : null,
    h('div', { class: 'small mb-2' }, 'The certificate\'s SHA-256 fingerprint (the phone shows it in the certificate\'s details): ',
      h('div', { class: 'font-monospace text-break' }, st.certificate.fingerprint)),
    h('div', { class: 'small' }, h('b', {}, first[0]), first[1], h('b', {}, first[2]), first[3])].filter(Boolean));
}
