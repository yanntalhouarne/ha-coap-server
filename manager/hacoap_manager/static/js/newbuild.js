// Firmware the boards should run (the release image, or else the newest battery build) that some
// don't yet: a notice on the dashboard and the Devices view, the simple view's Settings → Firmware
// (also from a dashboard link, in Home Assistant), and the firmware alert's button. Update all
// uses Firmware → Update boards' default options (stop at the first failure, low batteries skipped, a
// test the bootloader can take back).

import { ago, api, busy, h, linkMode, linkView, notify, state, svg, when } from './core.js';
import { ask } from './dialog.js';
import { renderJobs } from './updates.js';

const PLACES = ['dash-new-build', 'devices-new-build', 'fw-new-build'];
let newest = null;   // GET /api/firmware/newest: null when every board runs the newest build
let fetched = 0;
export const newestBuild = () => newest;

// Asked again after 20 s at most, or at once ('force': a build or an update just ended)
export async function loadNewBuild(force = false) {
  if (!force && Date.now() - fetched < 20000) { renderNewBuild(); return; }
  fetched = Date.now();
  try {
    newest = await api('GET', '/api/firmware/newest', undefined, { quiet: true });
  } catch {
    newest = null;  // the app busy: no notice
  }
  renderNewBuild();
}

const runningJob = () => [...state.jobs.values()].find((j) => ['running', 'paused'].includes(j.state));
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

function names(boards) {
  const shown = boards.slice(0, 4).map((b) => b.name);
  return shown.join(', ') + (boards.length > shown.length ? ` and ${boards.length - shown.length} more` : '');
}

// "Firmware 1.1.345 (built 10 min ago) isn't on 5 of 9 boards yet: ha-coap-1, ..."
function summary(target) {
  return [
    h('b', {}, `Firmware ${target.version}`),
    target.source === 'release'
      ? h('span', { title: 'The release image, chosen under Firmware → Images' }, ' (the release)')
      : h('span', { title: `Build ${target.build_id} (${target.profile}), ${when(target.built)}` }, ` (built ${ago(target.built)})`),
    ' isn’t on ', h('b', {}, `${target.boards.length} of ${plural(target.total, 'board')}`), ' yet: ',
    h('span', { class: 'board-names', title: target.boards.map((b) => `${b.name}: ${b.image_version || 'version unknown'}`).join('\n') },
      names(target.boards)),
  ];
}

function updateButton(target, extra = '') {
  const n = target.boards.length;
  return h('button', { class: `btn btn-sm btn-primary link-action${extra}`, type: 'button',
    title: 'One after the other; stops at the first failure, boards under the battery limit are skipped',
    onclick: (e) => busy(e.currentTarget, () => updateAll()) }, n === 1 ? 'Update it' : `Update all ${n}`);
}

export function renderNewBuild() {
  for (const id of PLACES) {
    const place = document.getElementById(id);
    if (!place) continue;
    place.classList.toggle('d-none', !newest);
    if (!newest) { place.replaceChildren(); continue; }
    place.replaceChildren(
      svg('svg', { class: 'icon new-build-icon', 'aria-hidden': 'true' }, svg('use', { href: '#i-circle-arrow-up' })),
      h('div', { class: 'new-build-text' }, ...summary(newest)),
      runningJob() ? h('span', { class: 'small text-body-secondary ms-auto' }, 'An update is running')
        : linkView() ? h('span', { class: 'small text-body-secondary ms-auto' }, 'Each board’s firmware update in Home Assistant updates it')
          : updateButton(newest, ' ms-auto'));
  }
  document.dispatchEvent(new Event('hacoap-firmware'));  // the simple view's Settings → Firmware
}

// The firmware alert's button: in the simple view, to the Firmware page (from a dashboard link, its
// Settings → Firmware); in the advanced view, Update all
export function firmwareAction(simpleView = false) {
  if (simpleView) {
    // From a dashboard link, its Settings page (Firmware in it); in the full app, the Firmware page
    if (!linkMode()) return h('a', { class: 'btn btn-sm btn-outline-primary text-nowrap', href: '#firmware' }, 'Firmware');
    return h('a', { class: 'btn btn-sm btn-outline-primary text-nowrap', href: '#more',
      onclick: () => setTimeout(() => document.getElementById('simple-firmware')?.scrollIntoView({ block: 'start' }), 50) },
    'Settings → Firmware');
  }
  if (linkView() || runningJob()) return null;
  return h('button', { class: 'btn btn-sm btn-outline-primary text-nowrap link-action', type: 'button',
    title: 'The boards not on it yet; stops at the first failure, boards under the battery limit are skipped',
    onclick: (e) => busy(e.currentTarget, async () => { await loadNewBuild(true); await updateAll(); }) }, 'Update all');
}

// ------------------------------------------------------------------ the simple view's Settings → Firmware

const DONE_TEXT = { updated: 'updated', 'already-current': 'had it already', failed: 'failed', skipped: 'skipped',
  cancelled: 'cancelled' };
const RESTART_STEPS = ['testing', 'making it permanent', 'rebooting', 'waiting for the device'];

function boardLine(target) {
  let text;
  if (target.status === 'queued') text = 'queued';
  else if (target.status !== 'running') text = DONE_TEXT[target.status] || target.status;
  else if (target.waiting_until) text = 'not answering, tried again shortly';
  else if (target.step === 'uploading') text = `receiving the firmware: ${Math.round(target.progress * 100)} %`;
  else if (RESTART_STEPS.includes(target.step)) text = 'restarting into the new firmware';
  else if (target.step === 'confirming') text = 'back: making it stay';
  else text = 'starting';
  return h('li', { class: target.status === 'failed' ? 'warn' : null, title: target.message || null },
    h('div', {}, h('div', {}, target.label), h('div', { class: 'small text-body-secondary' }, text)));
}

export function firmwareSection() {
  const job = runningJob();
  if (job) {
    const stoppable = job.targets.some((t) => t.status === 'running' && ['', 'connecting', 'uploading'].includes(t.step));
    return h('div', {},
      h('p', { class: 'mb-2' }, `Updating to firmware ${job.image_version}: one board after the other.`),
      h('ul', { class: 'simple-list' }, job.targets.map(boardLine)),
      job.cancelling ? h('p', { class: 'small text-body-secondary mt-2' }, 'Cancelling…')
        : h('button', { class: 'btn btn-sm btn-outline-danger mt-2 link-action', type: 'button',
          title: 'A board receiving the firmware stops (it keeps its firmware); one restarting finishes; the others won’t start',
          onclick: (e) => busy(e.currentTarget, async () => {
            const updated = await api('POST', `/api/updates/${job.id}/cancel`);
            state.jobs.set(updated.id, updated);
            document.dispatchEvent(new Event('hacoap-firmware'));
          }) }, stoppable ? 'Cancel' : 'Cancel the rest'));
  }
  if (!newest) return h('p', { class: 'text-body-secondary' }, 'Every board runs the newest firmware.');
  return h('div', {},
    h('p', { class: 'mb-2' }, ...summary(newest)),
    linkView() ? h('p', { class: 'small text-body-secondary' }, 'This view-only link can’t update them: each board’s firmware update in Home Assistant can.')
      : updateButton(newest),
    h('p', { class: 'small text-body-secondary mt-2 mb-0' },
      'One board after the other; it stops at the first failure, and boards under the battery limit are skipped. ',
      'A board that doesn’t start with the new firmware goes back to the old one.'));
}

// ------------------------------------------------------------------ Update all

async function updateAll() {
  const target = newest;
  if (!target || runningJob()) return;
  const list = target.boards.map((b) => `• ${b.name} (${b.image_version || 'version unknown'})`).join('\n');
  if (!await ask(`Update ${plural(target.boards.length, 'board')} to firmware ${target.version}?\n\n${list}\n\n`
    + 'One after the other; it stops at the first failure, and boards under the battery limit are skipped.',
  { ok: target.boards.length === 1 ? 'Update it' : `Update all ${target.boards.length}` })) return;
  let job = null;
  if (linkMode()) {
    // From a dashboard link: the image the fleet should run, with the default options only
    try {
      job = await api('POST', '/api/firmware/update-all', { image_hash: target.image_hash }, { quiet: true });
    } catch (error) {
      notify(error.message, 'danger');
      loadNewBuild(true).catch(() => {});
      return;
    }
  } else {
    const body = { image_hash: target.image_hash, targets: target.boards.map((b) => ({ device_id: b.device_id, transport: 'udp' })),
      stop_on_failure: true, staged: false, ignore_battery: false, permanent: false };
    // As Firmware → Update boards: an image your boards' bootloader would refuse (signed with the development
    // key), or boards with a development-key bootloader and an image signed with yours: asked first
    for (let attempt = 0; attempt < 3 && !job; attempt += 1) {
      try {
        job = await api('POST', '/api/updates', body, { quiet: true });
      } catch (error) {
        const unverified = /Start it anyway/.test(error.message) && !body.allow_unverified;
        const keyChange = /signed with the development key/.test(error.message) && !body.allow_key_change;
        if (!unverified && !keyChange) { notify(error.message, 'danger'); return; }
        if (!await ask(`${error.message}\n\nUpdate anyway?`, { ok: 'Update anyway', danger: true })) return;
        Object.assign(body, unverified ? { allow_unverified: true } : { allow_key_change: true });
      }
    }
  }
  if (!job) return;
  state.jobs.set(job.id, job);
  renderJobs();
  renderNewBuild();
  notify(`Updating ${plural(target.boards.length, 'board')} to ${target.version}`, 'info', 6000);
}
