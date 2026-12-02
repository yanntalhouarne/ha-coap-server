// Grafana's charts inside the app's pages: single panels of the ha-coap fleet dashboard
// (monitoring/grafana), served by the app under /grafana/ and signed in already (grafana.py).
// Shown only while Grafana answers (/api/status grafana); each loads when it comes into view.
// Which charts a card shows is ticked in its charts menu, and kept by the app (a setting each), so
// every device shows the same ones.

import { api, h, notify, state } from './core.js';

// Every chart the menus offer, by group: the dashboard's panel IDs (monitoring/make_dashboard.py
// checks they don't move)
export const CHARTS = [
  ['The plants', [[9, 'Soil moisture'], [10, 'Temperature'], [11, 'Air humidity']]],
  ['The batteries', [[13, 'Battery'], [14, 'Battery voltage']]],
  ['The network', [[17, 'Signal from its parent'], [18, 'Link margin at the router'], [19, 'Router changes per day'], [20, 'Round trip']]],
  ['The radios', [[22, 'Frames sent again'], [23, 'Frames lost per hour'], [24, 'Busy channel per hour']]],
  ['The boards', [[26, 'Restarts per day']]],
];
const TITLES = new Map(CHARTS.flatMap(([, charts]) => charts));
const ORDER = CHARTS.flatMap(([, charts]) => charts.map(([id]) => id));
const DEFAULTS = { grafana_board_panels: [17, 22, 19, 13], grafana_network_panels: [19, 17] };
const DASHBOARD = '/grafana/d-solo/hacoap-fleet/ha-coap-fleet';
const RANGES = [7, 30, 90];

export const grafanaAvailable = () => Boolean(state.status && state.status.grafana);

// Grafana's look to match the page's: dark when the page's background is
function theme() {
  const match = getComputedStyle(document.body).backgroundColor.match(/\d+(\.\d+)?/g);
  if (!match) return 'light';
  const [r, g, b] = match.map(Number);
  return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255 < 0.5 ? 'dark' : 'light';
}

function panelSource(panelId, days, board) {
  const query = new URLSearchParams({ orgId: '1', panelId: String(panelId), from: `now-${days}d`, to: 'now', theme: theme() });
  if (board) query.set('var-board', board);
  return `${DASHBOARD}?${query}`;
}

// The charts ticked for a card (its setting), the ones the menus know, in the menus' order
function chosen(setting) {
  const ids = (state.status && state.status.settings && state.status.settings[setting]) || DEFAULTS[setting] || [];
  return ORDER.filter((id) => ids.includes(id));
}

let remembered = 30;
try { remembered = Number(localStorage.getItem('hacoap-grafana-days')) || 30; } catch (error) { /* the default */ }

const shown = new Map();  // each card's box: what it shows, to draw it again when the status comes

// The status came (the page asks for it after drawing itself): the cards drawn before it, again
export function refreshGrafanaCards() {
  for (const [, args] of shown) renderGrafanaCard(...args);
}

// Its charts in the box: the frames of charts still ticked are kept (not loaded again)
function draw(card, setting, board) {
  const kept = new Map([...card.box.querySelectorAll('iframe')].map((frame) => [frame.getAttribute('src'), frame]));
  const ids = chosen(setting);
  card.box.replaceChildren(...(ids.length
    ? ids.map((id) => {
      const src = panelSource(id, remembered, board);
      return kept.get(src) || h('iframe', { class: 'grafana-panel', src, title: TITLES.get(id), loading: 'lazy' });
    })
    : [h('p', { class: 'small text-body-secondary mb-0' }, 'No charts ticked: choose them in the charts menu above.')]));
}

// The charts menu: every chart, ticked as the card shows them; a change is kept by the app
function renderChooser(card, setting, board) {
  if (!card.chooser) return;
  const ids = chosen(setting);
  card.chooser.replaceChildren(...CHARTS.flatMap(([group, charts]) => [
    h('div', { class: 'grafana-chooser-group' }, group),
    ...charts.map(([id, title]) => h('label', {},
      h('input', { type: 'checkbox', class: 'form-check-input mt-0', checked: ids.includes(id),
        onchange: (event) => choose(card, setting, board, id, event.currentTarget.checked) }),
      title)),
  ]));
}

async function choose(card, setting, board, id, on) {
  const before = chosen(setting);
  const after = ORDER.filter((each) => (each === id ? on : before.includes(each)));
  state.status.settings[setting] = after;
  draw(card, setting, board);
  try {
    await api('PUT', '/api/settings', { [setting]: after }, { quiet: true });
  } catch (error) {
    state.status.settings[setting] = before;   // not kept: as it was
    notify(`The charts weren't saved: ${error.message}`, 'warning');
    draw(card, setting, board);
    renderChooser(card, setting, board);
  }
}

// Fills a card: the charts ticked in its setting, for one board (or every board), over 7, 30 or 90 days.
// card: {box, select, chooser (its charts menu), nav (optional: its entry in the page's section menu)}
export function renderGrafanaCard(card, setting, board = '') {
  shown.set(card.box, [card, setting, board]);
  card.box.closest('.card').classList.toggle('d-none', !grafanaAvailable());
  if (card.nav) card.nav.classList.toggle('d-none', !grafanaAvailable());
  if (!grafanaAvailable()) return;
  if (!card.select.dataset.ready) {
    card.select.replaceChildren(...RANGES.map((days) => h('option', { value: String(days), selected: days === remembered }, `${days} days`)));
    card.select.addEventListener('change', () => {
      remembered = Number(card.select.value);
      try { localStorage.setItem('hacoap-grafana-days', String(remembered)); } catch (error) { /* this page only */ }
      const [, latestSetting, latestBoard] = shown.get(card.box);
      draw(card, latestSetting, latestBoard);
    });
    card.select.dataset.ready = '1';
  }
  card.select.value = String(remembered);
  renderChooser(card, setting, board);
  // Not drawn again when nothing changed (a refresh of the board's page): the frames keep their charts
  const key = `${board}|${remembered}|${theme()}|${chosen(setting).join(',')}`;
  if (card.box.dataset.key === key) return;
  card.box.dataset.key = key;
  draw(card, setting, board);
}
