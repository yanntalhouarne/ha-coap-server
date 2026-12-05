// The Network tab: how well each board's link really works, over the last day and week
// (linkhealth.py on the app's side): the app's own reads of it, every 15 minutes, and whether it
// answered them, with how many requests had to be sent again (both ways of its link: the messages
// down to a sleepy board too); and its radio's own counters, how many frames it had to send again.
// For the "reads answered" and "radio resends" lenses, and a board's details. Nothing here asks a
// board for anything.

import { api, h } from './core.js';

export const boardLinks = new Map();  // device_id → {reads: {day, week}, radio: {day, week}}
let loadedAt = 0;
const KEEP_MS = 5 * 60 * 1000;   // asked again after this long (or when asked to)
const MIN_READS = 4;             // fewer reads than this in a window: not enough to say
const MIN_FRAMES = 200;          // ...or frames (a board sends ~1,200 an hour: its polls every 3 s)
const WINDOWS = [['day', 'last 24 h'], ['week', 'last 7 days']];

// Whether it was asked anew (false: what's kept is recent enough)
export async function loadBoardLinks(force = false) {
  if (!force && Date.now() - loadedAt < KEEP_MS) return false;
  const found = await api('GET', '/api/network/board-links', undefined, { quiet: true });
  boardLinks.clear();
  for (const [deviceId, links] of Object.entries(found)) boardLinks.set(deviceId, links);
  loadedAt = Date.now();
  return true;
}

const share = (part, whole) => {
  const p = (100 * part) / whole;
  return `${p > 0 && p < 10 ? p.toFixed(1) : Math.round(p)} %`;
};
const count = (n) => Number(n).toLocaleString();
const enoughReads = (totals) => (totals && totals.reads >= MIN_READS ? totals : null);
const enoughFrames = (sums) => (sums && sums.tx >= MIN_FRAMES ? sums : null);

// The last day's, else the week's (just after it started counting)
function windowed(deviceId, kind, enough) {
  const links = boardLinks.get(deviceId);
  for (const [window, label] of WINDOWS) {
    const found = links && links[kind] ? enough(links[kind][window]) : null;
    if (found) return { ...found, label };
  }
  return null;
}

function readsText(t) {
  return `answered ${t.answered} of ${t.reads} reads` + (t.requests ? `, ${share(t.resends, t.requests)} of the requests sent again` : '');
}

function radioText(r) {
  return [`${share(r.retry, r.tx)} of its frames sent again`, r.tx_fail ? `${count(r.tx_fail)} given up on` : 'none given up on',
    r.cca ? `${count(r.cca)} not sent: the channel was busy` : '',
    r.attach ? `${count(r.attach)} ${r.attach === 1 ? 'attempt' : 'attempts'} to attach again` : '']
    .filter(Boolean).join(', ');
}

// The rings (network.js's lensRing): {fraction, tone, text}
export function readsRing(device) {
  const t = windowed(device.device_id, 'reads', enoughReads);
  if (!t) return { fraction: null, tone: 'off', text: 'reads answered: not enough counted yet' };
  const answered = t.answered / t.reads;
  const resent = t.requests ? t.resends / t.requests : 0;
  return { fraction: answered, tone: answered < 0.9 || resent > 0.3 ? 'bad' : answered < 0.98 || resent > 0.1 ? 'warn' : 'ok',
    text: `${readsText(t)} (${t.label})` };
}

export function radioRing(device) {
  const r = windowed(device.device_id, 'radio', enoughFrames);
  if (!r) return { fraction: null, tone: 'off', text: 'radio: not enough counted yet' };
  const resent = r.retry / r.tx;
  const failed = r.tx_fail / r.tx;
  return { fraction: Math.max(0, 1 - resent), tone: failed > 0.01 || resent > 0.25 ? 'bad' : resent > 0.1 ? 'warn' : 'ok',
    text: `${radioText(r)} (${r.label})` };
}

// In a board's details: both, over the day and the week
export function boardLinkDetails(deviceId) {
  const links = boardLinks.get(deviceId) || {};
  const rows = [];
  for (const what of ['reads', 'radio']) {
    for (const [window, label] of WINDOWS) {
      const found = what === 'reads' ? enoughReads(links.reads && links.reads[window]) : enoughFrames(links.radio && links.radio[window]);
      if (found) rows.push([`${what === 'reads' ? 'The app\'s reads' : 'Its radio'}, ${label}`,
        what === 'reads' ? readsText(found) : `${radioText(found)} (${count(found.tx)} frames)`]);
    }
  }
  const head = h('b', {}, 'How its link works');
  if (!rows.length) {
    return h('div', { class: 'mt-2' }, head, h('div', { class: 'small text-body-secondary' },
      'Not enough counted yet: the app counts its reads of the board, and its radio\'s resends, as they come.'));
  }
  return h('div', { class: 'mt-2' }, head,
    h('table', { class: 'table table-sm mb-0' }, h('tbody', {}, rows.map(([what, text]) =>
      h('tr', {}, h('th', { class: 'fw-normal text-body-secondary' }, what), h('td', {}, text))))),
    h('div', { class: 'small text-body-secondary' }, 'The app reads each board every 15 minutes: a request sent again ',
      'had no answer in time, one way or the other. Its radio sends a frame again when its parent doesn\'t acknowledge ',
      'it, mostly its polls every 3 s. A few % is normal; much more is a weak or noisy spot.'));
}
