// Grafana's charts inside the app's pages: single panels of the ha-coap fleet dashboard
// (monitoring/grafana), served by the app under /grafana/ and signed in already (grafana.py).
// Shown only while Grafana answers (/api/status grafana); each loads when it comes into view.

import { h, state } from './core.js';

// The dashboard's panels the app shows (their IDs in monitoring/make_dashboard.py, which checks them)
export const PANELS = { battery: 13, signal: 17, routerChanges: 19, framesAgain: 22 };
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

function panel(panelId, title, days, board) {
  const query = new URLSearchParams({ orgId: '1', panelId: String(panelId), from: `now-${days}d`, to: 'now', theme: theme() });
  if (board) query.set('var-board', board);
  return h('iframe', { class: 'grafana-panel', src: `${DASHBOARD}?${query}`, title, loading: 'lazy' });
}

let remembered = 30;
try { remembered = Number(localStorage.getItem('hacoap-grafana-days')) || 30; } catch (error) { /* the default */ }

const shown = new Map();  // each card's box: what it shows, to draw it again when the status comes

// The status came (the page asks for it after drawing itself): the cards drawn before it, again
export function refreshGrafanaCards() {
  for (const [, args] of shown) renderGrafanaCard(...args);
}

// Fills a card: its panels for one board (or every board), with 7, 30 or 90 days to choose.
// card: {box, select, nav (optional: its entry in the page's section menu)}; panels: [[panelId, title]]
export function renderGrafanaCard(card, panels, board = '') {
  shown.set(card.box, [card, panels, board]);
  card.box.closest('.card').classList.toggle('d-none', !grafanaAvailable());
  if (card.nav) card.nav.classList.toggle('d-none', !grafanaAvailable());
  if (!grafanaAvailable()) return;
  const draw = () => card.box.replaceChildren(...panels.map(([id, title]) => panel(id, title, remembered, board)));
  if (!card.select.dataset.ready) {
    card.select.replaceChildren(...RANGES.map((days) => h('option', { value: String(days), selected: days === remembered }, `${days} days`)));
    card.select.addEventListener('change', () => {
      remembered = Number(card.select.value);
      try { localStorage.setItem('hacoap-grafana-days', String(remembered)); } catch (error) { /* this page only */ }
      draw();
    });
    card.select.dataset.ready = '1';
  }
  card.select.value = String(remembered);
  // Not drawn again when nothing changed (a refresh of the board's page): the frames keep their charts
  const key = `${board}|${remembered}|${theme()}`;
  if (card.box.dataset.key === key) return;
  card.box.dataset.key = key;
  draw();
}
