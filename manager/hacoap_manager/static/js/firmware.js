// The Firmware page: what the boards run (one line per image), the newest firmware some don't run
// yet (with Update all), the updates running; then its parts, #firmware/<part>: Update boards,
// Build, Images (the library) and History. The old #updates, #images and #builds open their part.

import { api, busy, h, state } from './core.js';
import { deviceName, loadDevices } from './devices.js';
import { loadHistory, renderUpdateDevices, renderUpdateForm } from './updates.js';
import { loadBuilds, loadImages } from './images.js';
import { loadBuildsTab } from './builds.js';
import { loadNewBuild, newestBuild } from './newbuild.js';

export const FIRMWARE_PARTS = ['update', 'build', 'images', 'history'];
export const OLD_FIRMWARE_ROUTES = { updates: 'firmware/update', images: 'firmware/images', builds: 'firmware/build' };

const page = () => document.getElementById('tab-firmware');
const shown = () => !page().classList.contains('d-none');
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

export function loadFirmware(part) {
  part = FIRMWARE_PARTS.includes(part) ? part : 'update';
  for (const button of document.querySelectorAll('#fw-parts button')) {
    const active = button.dataset.part === part;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', String(active));
  }
  for (const block of page().querySelectorAll('.fw-part')) block.classList.toggle('d-none', block.dataset.part !== part);
  loadNewBuild().catch(() => {});
  // The image list (state.images) is needed by the boards' lines too; the form is filled meanwhile
  renderUpdateForm().then(renderRunning, () => {});
  if (part === 'images') { loadImages().catch(() => {}); loadBuilds().catch(() => {}); }
  if (part === 'build') loadBuildsTab();
  if (part === 'history') loadHistory().catch(() => {});
}

for (const button of document.querySelectorAll('#fw-parts button')) {
  button.addEventListener('click', () => {
    history.replaceState(null, '', `#firmware/${button.dataset.part}`);
    loadFirmware(button.dataset.part);
  });
}

// A board's news (its firmware read, an update done): the lines and the update form's list again
export function onDevicesChanged() {
  if (!shown()) return;
  renderUpdateDevices();
  renderRunning();
}
document.addEventListener('hacoap-firmware', () => { if (shown()) renderRunning(); });  // the newest firmware read again

// What the boards run: one line per image, the most boards first, then the boards not read yet
function renderRunning() {
  const box = document.getElementById('fw-running');
  const groups = new Map();
  for (const device of state.devices.values()) {
    const key = device.image_hash || '';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(device);
  }
  if (!groups.size) {
    box.replaceChildren(h('p', { class: 'text-body-secondary mb-0' }, 'No boards yet: find them on the Devices page.'));
    return;
  }
  const target = newestBuild();
  const byName = (a, b) => deviceName(a).localeCompare(deviceName(b));
  const lines = [...groups].sort((a, b) => (a[0] === '') - (b[0] === '') || b[1].length - a[1].length).map(([hash, boards]) => {
    const image = (state.images || []).find((i) => i.hash === hash);
    const version = (boards.find((d) => d.image_version) || {}).image_version || (image && image.version);
    const names = boards.sort(byName).flatMap((d, i) => [i ? ', ' : '',
      h('a', { href: `#device/${encodeURIComponent(d.device_id)}` }, deviceName(d))]);
    return h('div', { class: 'fw-group' },
      h('div', { class: 'fw-version', title: hash ? `Image ${hash}${image && image.notes ? `\n${image.notes}` : ''}` : null },
        hash ? `v${version || '?'}` : 'Not read yet',
        state.release && state.release.hash === hash ? h('span', { class: 'badge text-bg-primary' }, '★ release') : null,
        target && target.source === 'build' && target.image_hash === hash ? h('span', { class: 'badge text-bg-info' }, 'newest build') : null),
      h('div', { class: 'fw-boards' }, h('b', {}, plural(boards.length, 'board')), ': ', ...names,
        hash ? null : h('button', { class: 'btn btn-link btn-sm p-0 ms-2 align-baseline', type: 'button',
          onclick: (e) => busy(e.currentTarget, async () => {
            await api('POST', '/api/slots/read-all');
            await loadDevices();
            renderRunning();
          }) }, 'Read their firmware')));
  });
  box.replaceChildren(h('div', { class: 'fw-groups' }, ...lines));
}
