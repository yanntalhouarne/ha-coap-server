// A firmware build newer than what some boards run: a notice on the dashboard and the Devices
// view, with a button that updates them all, with the Updates tab's default options (stop at the
// first failure, low batteries skipped, a test the bootloader can take back).

import { ago, api, busy, h, notify, state, svg, when } from './core.js';
import { renderJobs } from './updates.js';

const PLACES = ['dash-new-build', 'devices-new-build'];
let newest = null;   // GET /api/firmware/newest: null when every board runs the newest build
let fetched = 0;

// Asked again after 20 s at most, or at once ('force': a build or an update just ended)
export async function loadNewBuild(force = false) {
  if (!force && Date.now() - fetched < 20000) { renderNewBuild(); return; }
  fetched = Date.now();
  try {
    newest = await api('GET', '/api/firmware/newest', undefined, { quiet: true });
  } catch {
    newest = null;  // a view-only link, or the app busy: no notice
  }
  renderNewBuild();
}

const running = () => [...state.jobs.values()].some((j) => ['running', 'paused'].includes(j.state));

function names(boards) {
  const shown = boards.slice(0, 4).map((b) => b.name);
  return shown.join(', ') + (boards.length > shown.length ? ` and ${boards.length - shown.length} more` : '');
}

export function renderNewBuild() {
  for (const id of PLACES) {
    const place = document.getElementById(id);
    if (!place) continue;
    place.classList.toggle('d-none', !newest);
    if (!newest) { place.replaceChildren(); continue; }
    const n = newest.boards.length;
    const busyNow = running();
    const fromLink = state.status?.access === 'link';  // a dashboard link (in Home Assistant): it can't start an update
    place.replaceChildren(
      svg('svg', { class: 'icon new-build-icon', 'aria-hidden': 'true' }, svg('use', { href: '#i-circle-arrow-up' })),
      h('div', { class: 'new-build-text' },
        h('b', {}, `Firmware ${newest.version}`),
        newest.source === 'release'
          ? h('span', { title: 'The release image, chosen on the Images tab' }, ' (the release)')
          : h('span', { title: `Build ${newest.build_id} (${newest.profile}), ${when(newest.built)}` }, ` (built ${ago(newest.built)})`),
        ' isn’t on ',
        h('b', {}, `${n} of ${newest.total} board${newest.total === 1 ? '' : 's'}`), ' yet: ',
        h('span', { title: newest.boards.map((b) => `${b.name}: ${b.image_version || 'version unknown'}`).join('\n') }, names(newest.boards))),
      busyNow
        ? h('span', { class: 'small text-body-secondary ms-auto' }, 'An update is running')
        : fromLink
        ? h('span', { class: 'small text-body-secondary ms-auto' }, 'Update them from the fleet manager, or each board’s firmware update in Home Assistant')
        : h('button', { class: 'btn btn-sm btn-primary ms-auto link-action', type: 'button',
          title: 'Stops at the first failure; boards under the battery limit are skipped (the Updates tab’s defaults)',
          onclick: (e) => busy(e.currentTarget, () => updateAll()) }, `Update ${n === 1 ? 'it' : `all ${n}`}`));
  }
}

// The firmware alert's button (the alerts list): Update all, as the notice's; none from a link
export function firmwareAction() {
  if (state.status?.access === 'link' || running()) return null;
  return h('button', { class: 'btn btn-sm btn-outline-primary text-nowrap link-action', type: 'button',
    title: 'The boards not on it yet; stops at the first failure, boards under the battery limit are skipped',
    onclick: (e) => busy(e.currentTarget, async () => { await loadNewBuild(true); await updateAll(); }) }, 'Update all');
}

async function updateAll() {
  const target = newest;
  if (!target || running()) return;
  const list = target.boards.map((b) => `• ${b.name} (${b.image_version || 'version unknown'})`).join('\n');
  if (!confirm(`Update ${target.boards.length} board${target.boards.length === 1 ? '' : 's'} to firmware ${target.version}?\n\n${list}\n\n`
    + 'One after the other; it stops at the first failure, and boards under the battery limit are skipped.')) return;
  const body = { image_hash: target.image_hash, targets: target.boards.map((b) => ({ device_id: b.device_id, transport: 'udp' })),
    stop_on_failure: true, staged: false, ignore_battery: false, permanent: false };
  let job = null;
  // As the Updates tab: an image your boards' bootloader would refuse (signed with the development
  // key), or boards with a development-key bootloader and an image signed with yours: asked first
  for (let attempt = 0; attempt < 3 && !job; attempt += 1) {
    try {
      job = await api('POST', '/api/updates', body, { quiet: true });
    } catch (error) {
      const unverified = /Start it anyway/.test(error.message) && !body.allow_unverified;
      const keyChange = /signed with the development key/.test(error.message) && !body.allow_key_change;
      if (!unverified && !keyChange) { notify(error.message, 'danger'); return; }
      if (!confirm(`${error.message}\n\nUpdate anyway?`)) return;
      Object.assign(body, unverified ? { allow_unverified: true } : { allow_key_change: true });
    }
  }
  if (!job) return;
  state.jobs.set(job.id, job);
  renderJobs();
  renderNewBuild();
  notify(`Updating ${target.boards.length} board${target.boards.length === 1 ? '' : 's'} to ${target.version}: each one's progress shows in the Devices list`, 'info', 6000);
}
