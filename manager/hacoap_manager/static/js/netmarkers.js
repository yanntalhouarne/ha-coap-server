// The Network tab: changes marked (a board moved, a new antenna, a router added), each with the
// links before and after it, measure by measure (linkhealth.compare on the app's side): in "before
// & after" under the map, and a board's own in its details. Marking one: there, or from a board's
// details. Nothing here asks a board for anything.

import { ago, api, busy, h, linkMode, notify, state, when } from './core.js';
import { ask } from './dialog.js';
import { deviceName } from './devices.js';
import { showMore } from './netframe.js';

let markers = [];
const VERDICTS = { better: ['better', 'text-success'], worse: ['worse', 'text-danger'], same: ['same', 'text-body-secondary'] };

export async function loadMarkers() {
  markers = await api('GET', '/api/network/markers', undefined, { quiet: true });
  renderMarkers();
  return markers;
}

const boardName = (deviceId) => {
  const device = state.devices.get(deviceId);
  return device ? deviceName(device) : deviceId;
};
const value = (v, unit) => (v === null || v === undefined ? '–' : `${v}${unit === '%' ? ' %' : unit ? ` ${unit}` : ''}`);
const verdict = (v) => {
  const [text, tone] = VERDICTS[v] || ['too little to say', 'text-body-secondary'];
  return h('span', { class: tone }, text);
};
const side = (hours) => (hours >= 48 ? `${Math.round(hours / 24)} days` : `${Math.round(hours)} h`);

// "the 14 → 17 dB signal: better"
function changeLine(m) {
  return h('span', { class: 'marker-change' }, `${m.label} ${value(m.before, m.unit)} → ${value(m.after, m.unit)} `, verdict(m.verdict));
}

// Whether it's compared yet, and how it went: a line
function statusLine(marker) {
  if (marker.status === 'too_early') {
    return h('div', { class: 'small text-body-secondary' }, `Compared from ${when(marker.ready_at)}: 6 hours after it at least.`);
  }
  const counts = [marker.better ? `${marker.better} better` : '', marker.worse ? `${marker.worse} worse` : ''].filter(Boolean);
  return h('div', { class: 'small text-body-secondary' }, `${side(marker.side_h)} before and after it`,
    counts.length ? `: ${counts.join(', ')}` : ': no clear change yet');
}

// One board's measures: a table (a board's marker), or its changes on a line (the whole network's)
function boardTable(board) {
  if (!board.metrics.length) return h('div', { class: 'small text-body-secondary' }, 'Nothing measured on either side yet.');
  return h('table', { class: 'table table-sm mb-0 marker-table' },
    h('thead', {}, h('tr', {}, h('th', {}, ''), h('th', {}, 'before'), h('th', {}, 'after'), h('th', {}, ''))),
    h('tbody', {}, board.metrics.map((m) => h('tr', {},
      h('th', { class: 'fw-normal text-body-secondary' }, m.label), h('td', {}, value(m.before, m.unit)),
      h('td', {}, value(m.after, m.unit)), h('td', {}, verdict(m.verdict))))));
}

function boardLine(board) {
  const changed = board.metrics.filter((m) => m.verdict === 'better' || m.verdict === 'worse');
  return h('li', {}, h('b', {}, board.name), ': ',
    changed.length ? changed.flatMap((m, i) => (i ? ['; ', changeLine(m)] : [changeLine(m)]))
      : h('span', { class: 'text-body-secondary' }, board.metrics.some((m) => m.verdict === 'same') ? 'the same' : 'too little to say'));
}

function markerCard(marker, { onlyBoard = null } = {}) {
  const remove = linkMode() ? null : h('button', { class: 'btn btn-sm btn-outline-danger', type: 'button', title: 'Remove this marker',
    onclick: async (event) => {
      const button = event.currentTarget;  // gone from the event once it's been answered
      if (!await ask(`Remove the marker "${marker.text}"? Only the marker goes: nothing else changes.`, { ok: 'Remove', danger: true })) return;
      busy(button, async () => {
        await api('DELETE', `/api/network/markers/${marker.id}`);
        await loadMarkers();
      });
    } }, 'Remove');
  const boards = onlyBoard ? marker.boards.filter((b) => b.device_id === onlyBoard) : marker.boards;
  return h('div', { class: 'marker-card' },
    h('div', { class: 'd-flex align-items-start gap-2' },
      h('div', { class: 'flex-grow-1' }, h('b', {}, marker.text),
        h('div', { class: 'small text-body-secondary' }, marker.device_id ? boardName(marker.device_id) : 'the whole network',
          ` · ${when(marker.time)}`, Date.now() / 1000 - marker.time < 86400 ? ` (${ago(marker.time)})` : '', marker.actor ? ` · by ${marker.actor}` : '')),
      remove),
    statusLine(marker),
    marker.status !== 'compared' ? null
      : marker.device_id || onlyBoard ? boards.map(boardTable)
        : h('ul', { class: 'list-unstyled small mb-0 marker-boards' }, boards.map(boardLine)));
}

// The form: the board (or the whole network), what changed, when (now by default)
function localNow() {
  const now = new Date();
  now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
  return now.toISOString().slice(0, 16);
}

function markerForm() {
  const devices = [...state.devices.values()].sort((a, b) => deviceName(a).localeCompare(deviceName(b)));
  const board = h('select', { class: 'form-select form-select-sm', id: 'marker-board', 'aria-label': 'What it is about' },
    h('option', { value: '' }, 'the whole network'), devices.map((d) => h('option', { value: d.device_id }, deviceName(d))));
  const text = h('input', { class: 'form-control form-control-sm', id: 'marker-text', maxlength: 200, autocomplete: 'off',
    placeholder: 'What changed: moved it to the shelf, a new antenna, a router in the hall…', 'aria-label': 'What changed' });
  const time = h('input', { class: 'form-control form-control-sm', id: 'marker-time', type: 'datetime-local', value: localNow(),
    max: localNow(), 'aria-label': 'When' });
  return h('form', { class: 'marker-form', onsubmit: (event) => {
    event.preventDefault();
    if (!text.value.trim()) { notify('Say what changed', 'warning'); text.focus(); return; }
    busy(event.submitter, async () => {
      const at = time.value ? new Date(time.value).getTime() / 1000 : null;
      await api('POST', '/api/network/markers', { text: text.value.trim(), device_id: board.value, time: at });
      text.value = '';
      time.value = localNow();
      await loadMarkers();
      notify('Marked: compared from 6 hours after it, over up to a week each side', 'success');
    });
  } },
  h('div', { class: 'small text-body-secondary mb-2' }, 'Mark a change you make, such as moving a board, a new antenna or ',
    'a router added: the app compares the links before and after it, on equal stretches (up to a week each side).'),
  h('div', { class: 'marker-fields' }, board, text, time, h('button', { class: 'btn btn-sm btn-primary text-nowrap', type: 'submit' }, 'Mark it')));
}

export function renderMarkers() {
  const box = document.getElementById('net-panel-markers');
  if (!box) return;
  const recent = markers.filter((m) => m.status === 'too_early').length;
  document.getElementById('net-markers-count').textContent = markers.length ? (recent ? `${recent} new` : markers.length) : '';
  const keep = document.getElementById('marker-text');
  const typed = keep ? { text: keep.value, board: document.getElementById('marker-board').value } : null;
  box.replaceChildren(h('div', { class: 'card-body' },
    linkMode() ? null : markerForm(),
    markers.length ? h('div', { class: 'marker-list' }, markers.map((m) => markerCard(m)))
      : h('div', { class: 'small text-body-secondary mt-2' }, 'No changes marked yet.')));
  if (typed) {
    document.getElementById('marker-text').value = typed.text;
    document.getElementById('marker-board').value = typed.board;
  }
}

// From a board's details: the form, for that board
export function markChange(deviceId) {
  showMore('markers');
  const board = document.getElementById('marker-board');
  if (!board) return;
  board.value = deviceId;
  const text = document.getElementById('marker-text');
  text.scrollIntoView({ behavior: 'smooth', block: 'center' });
  text.focus({ preventScroll: true });
}

// In a board's details: its changes marked (and the whole network's), and a way to mark one
export function markerDetails(deviceId) {
  const own = markers.filter((m) => m.device_id === deviceId || !m.device_id).slice(0, 3);
  return h('div', { class: 'mt-2' }, h('div', { class: 'd-flex align-items-center gap-2' }, h('b', { class: 'me-auto' }, 'Changes marked'),
    linkMode() ? null : h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button', onclick: () => markChange(deviceId) },
      'Mark a change')),
  own.length ? own.map((m) => markerCard(m, { onlyBoard: deviceId }))
    : h('div', { class: 'small text-body-secondary' }, 'None yet: mark one when you move it, or change its antenna, to see what it did.'));
}

document.getElementById('net-more-markers').addEventListener('click', () => { showMore('markers'); loadMarkers().catch(() => {}); });
