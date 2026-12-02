// The weather (weather.py): where the plants are (Settings → Weather), and on a board's page how
// its drying goes with the sunshine and the temperature outside, day by day.

import { api, busy, h, notify, svg, when } from './core.js';

const FACTORS = {
  sunshine: { label: 'sunshine', unit: 'kWh/m²', words: 'on sunny days', step: 'extra kWh/m² of sunshine' },
  temperature: { label: 'temperature outside', unit: '°C', words: 'on warm days', step: 'degree warmer outside' },
};

// ------------------------------------------------------------------ a board's drying and the weather

let shownFactor = null;

function scatter(board, factor) {
  const days = board.days.filter((d) => d[factor] !== null && d[factor] !== undefined);
  if (days.length < 2) return null;
  const W = 420, H = 170, left = 36, bottom = 26, top = 8, right = 8;
  const xs = days.map((d) => d[factor]), ys = days.map((d) => d.drying);
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)];
  const [y0, y1] = [Math.min(0, ...ys), Math.max(...ys) * 1.15 || 1];
  const X = (v) => left + ((v - x0) / ((x1 - x0) || 1)) * (W - left - right);
  const Y = (v) => H - bottom - ((v - y0) / ((y1 - y0) || 1)) * (H - bottom - top);
  const dots = days.map((d) => svg('circle', { cx: X(d[factor]), cy: Y(d.drying), r: 4, class: 'dot' },
    svg('title', {}, `${d.day}: dried ${d.drying.toFixed(1)} %, ${d[factor]} ${FACTORS[factor].unit}`)));
  // The line through them (its slope as the app found it, through their middle)
  let fit = null;
  if (board.model.factor === factor) {
    const mx = xs.reduce((a, b) => a + b, 0) / xs.length, my = ys.reduce((a, b) => a + b, 0) / ys.length;
    const at = (v) => my + board.per_unit * (v - mx);
    fit = svg('line', { x1: X(x0), y1: Y(at(x0)), x2: X(x1), y2: Y(at(x1)), class: 'fit' });
  }
  const fmt = (v) => (Math.abs(v) >= 10 ? Math.round(v) : Math.round(v * 10) / 10);
  return svg('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img',
    'aria-label': `Soil moisture lost each day against the day's ${FACTORS[factor].label}` },
  svg('line', { x1: left, y1: H - bottom, x2: W - right, y2: H - bottom, class: 'axis' }),
  svg('line', { x1: left, y1: top, x2: left, y2: H - bottom, class: 'axis' }),
  svg('text', { x: left - 4, y: Y(y1) + 4, 'text-anchor': 'end' }, `${fmt(y1)}`),
  svg('text', { x: left - 4, y: Y(y0) + 4, 'text-anchor': 'end' }, `${fmt(y0)}`),
  svg('text', { x: left, y: H - 8 }, `${fmt(x0)}`),
  svg('text', { x: W - right, y: H - 8, 'text-anchor': 'end' }, `${fmt(x1)} ${FACTORS[factor].unit}`),
  svg('text', { x: (left + W) / 2, y: H - 8, 'text-anchor': 'middle' }, FACTORS[factor].label),
  fit, ...dots);
}

// Below a board's charts: each day's drying against that day's weather, and what the app makes of it
export function dryingAndWeather(board) {
  if (!board || !board.enabled || !board.model) return null;
  const { model } = board;
  const box = h('div', { class: 'drying-weather mt-3' });
  const draw = () => {
    const factor = shownFactor && FACTORS[shownFactor] ? shownFactor : (model.factor || 'sunshine');
    const r = (f) => (model.compared && model.compared[f] !== undefined ? model.compared[f].toFixed(2) : '–');
    let text;
    if (model.factor) {
      const f = FACTORS[model.factor];
      text = `It dries faster ${f.words}: about ${board.per_unit.toFixed(1)} % more a day for each ${f.step} `
        + `(correlation ${model.r.toFixed(2)} over ${model.days} days). Its watering forecast takes the coming days' weather into account.`;
    } else if (model.days >= board.min_days) {
      text = `No clear link with the weather yet (correlation with the sunshine ${r('sunshine')}, with the temperature outside `
        + `${r('temperature')}, over ${model.days} days; ${board.min_r} at least would count): its watering forecast goes by its recent drying alone.`;
    } else {
      text = `${model.days} day${model.days === 1 ? '' : 's'} compared so far: it takes ${board.min_days} days of drying (between `
        + 'waterings, with readings all day) to tell whether the weather changes how fast it dries.';
    }
    const chooser = h('div', { class: 'btn-group btn-group-sm ms-auto', role: 'group' }, Object.entries(FACTORS).map(([key, f]) =>
      h('button', { type: 'button', class: `btn btn-outline-secondary${key === factor ? ' active' : ''}`,
        onclick: () => { shownFactor = key; draw(); } }, f.label)));
    box.replaceChildren(
      h('div', { class: 'd-flex flex-wrap align-items-center gap-2 mb-1' }, h('b', { class: 'small' }, 'Drying and the weather'), chooser),
      h('div', { class: 'small text-body-secondary mb-1' }, text),
      board.days.length >= 2 ? scatter(board, factor) : null,
      board.days.length >= 2 ? h('div', { class: 'small text-body-secondary' },
        'Each dot is a day: the soil moisture it lost (%) against that day\'s weather. Point at one for its date.') : null);
  };
  draw();
  return box;
}

// ------------------------------------------------------------------ Settings → Weather

function weatherSummary(st) {
  if (!st.enabled) return h('span', { class: 'text-body-secondary' }, 'Off: no place chosen.');
  const now = st.now;
  const parts = [h('div', {}, h('b', {}, st.place), now && now.temperature !== null
    ? ` · ${Math.round(now.temperature)} °C outside now, ${Math.round(now.cloud ?? 0)} % cloud` : '')];
  if (st.days && st.days.length) {
    parts.push(h('div', { class: 'text-body-secondary' }, 'Coming days: ', st.days.map((d) => {
      const date = new Date(`${d.day}T12:00:00`).toLocaleDateString([], { weekday: 'short' });
      return `${date} ${Math.round(d.low)}–${Math.round(d.high)} °C, ${d.sunshine.toFixed(1)} kWh/m² of sun`
        + `${d.precipitation >= 0.5 ? `, ${d.precipitation} mm of rain` : ''}`;
    }).join(' · ')));
  }
  parts.push(h('div', { class: st.error ? 'text-warning' : 'text-body-secondary' },
    st.error ? `${st.error} (it tries again within the hour)` : st.updated ? `Updated ${when(st.updated)}.` : 'Not fetched yet.'));
  return h('div', {}, parts);
}

export async function loadWeather() {
  const box = document.getElementById('weather-state');
  if (!box) return;
  const st = await api('GET', '/api/weather', undefined, { quiet: true }).catch(() => null);
  if (!st) return;
  box.replaceChildren(weatherSummary(st));
  document.getElementById('weather-off').classList.toggle('d-none', !st.enabled);
}

async function choosePlace(place) {
  const name = [place.name, place.region, place.country].filter(Boolean).join(', ');
  document.getElementById('weather-results').replaceChildren(h('span', { class: 'text-body-secondary' },
    `Getting the last 92 days of weather for ${name}…`));
  try {
    await api('PUT', '/api/weather', { place: name, latitude: place.latitude, longitude: place.longitude });
    notify(`The weather is for ${name} now`, 'success', 4000);
  } catch (error) { /* said */ }
  document.getElementById('weather-results').replaceChildren();
  document.getElementById('weather-query').value = '';
  loadWeather();
}

document.getElementById('weather-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const query = document.getElementById('weather-query').value.trim();
  const results = document.getElementById('weather-results');
  if (query.length < 2) return;
  busy(event.submitter || document.getElementById('weather-search'), async () => {
    const places = await api('GET', `/api/weather/places?q=${encodeURIComponent(query)}`);
    results.replaceChildren(places.length
      ? h('div', { class: 'list-group' }, places.map((p) => h('button', { type: 'button', class: 'list-group-item list-group-item-action py-1',
        onclick: () => choosePlace(p) }, h('b', {}, p.name), h('span', { class: 'text-body-secondary' },
        ` ${[p.region, p.country].filter(Boolean).join(', ')} (${p.latitude}, ${p.longitude})`))))
      : h('span', { class: 'text-body-secondary' }, 'No place found by that name.'));
  });
});

document.getElementById('weather-off').addEventListener('click', (event) => busy(event.target, async () => {
  await api('PUT', '/api/weather', { place: '' });
  loadWeather();
}));
