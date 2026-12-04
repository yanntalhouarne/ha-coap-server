// The simple view (js/mode.js): the plants as cards, a plant's page, the alerts, and a few
// settings, with tabs at the bottom; made for a phone first. Everything else is in the advanced
// view, one link away.

import { ago, api, busy, h, linkMode, linkView, notify, onUsb, pct, photoUrl, powerText, state, svg } from './core.js';
import { linkMargin, waterIn } from './network.js';
import { firmwareSection, loadNewBuild } from './newbuild.js';
import { daysText, alertItem, dismissAllAlerts, notificationsOn, toggleNotifications } from './dashboard.js';
import { lineChart } from './charts.js';
import { devicePath, pingDevice, updateBadge } from './devices.js';
import { showPumping, startPumping, waitForBoard } from './motion.js';
import { setTheme } from './themes.js';
import { refillTank, tankBar, tankLasts, tankText, wateringReport } from './watering.js';
import { byWhom } from './timeline.js';
import { careDone, careSection, dueText, everyText, isDue } from './care.js';

const simple = { route: null, plants: [], plantId: null, fromWall: false, soon: null, openWater: false };

// How the plants show: as cards, as the Today list (what to do, then a row per plant), or by
// room. A dashboard link's address can choose (&layout=today), else this browser's choice.
const LAYOUT_KEY = 'hacoap.plants-layout';
const LAYOUTS = ['cards', 'today', 'rooms'];
export function plantsLayout() {
  const asked = new URLSearchParams(location.search).get('layout');
  if (LAYOUTS.includes(asked)) return asked;
  try {
    const kept = localStorage.getItem(LAYOUT_KEY);
    return LAYOUTS.includes(kept) ? kept : 'cards';
  } catch (error) { return 'cards'; }
}
function setPlantsLayout(layout) {
  try { localStorage.setItem(LAYOUT_KEY, layout); } catch (error) { /* private window: for this visit only */ }
}

const PUMP_SECONDS = [1, 2, 3, 4, 5, 6, 7, 8, 9];

// Opened with a dashboard link: the rest of the app opens outside the dashboard (a new tab, or the
// browser from a phone app), at its address without the key, where signing in works and sticks
const fullApp = (route) => ({ href: `${location.origin}/${route}`, target: '_blank', rel: 'noopener' });  // the board's run time: one digit
const icon = (name) => svg('svg', { class: 'icon', 'aria-hidden': 'true' }, svg('use', { href: `#i-${name}` }));
const plantHref = (id) => `#plant/${encodeURIComponent(id)}`;
const has = (v) => v !== null && v !== undefined;

// What a plant is called: the name given to it (its plant field), big; the board's own name
// (often ha-coap-<ID>) small under it, when it's another one
// The name given to it, and the board's own one (the wall's list has it as 'board'; a device, as 'name')
const title = (p) => (p.plant || '').trim() || p.name || p.device_id;
const own = (p) => p.board || p.name || p.device_id;
const boardName = (p) => (own(p) !== title(p) ? own(p) : '');

// A simple route was shown: draw it
export async function loadSimple(route, rest, fromWall) {
  simple.route = route;
  renderSimpleAlerts();
  if (route === 'plants') await loadPlants();
  if (route === 'plant') await loadPlant(decodeURIComponent(rest.join('/')), fromWall);
  if (route === 'alerts') await loadSimpleFeed();
  if (route === 'more') renderSimpleMore();
}

// A board's readings changed: the plants or its page again, at most every few seconds
export function refreshSimple(deviceId) {
  const route = location.hash.slice(1);
  const onPlants = route === 'plants' || (route === '' && simple.route === 'plants');
  const onPlant = route === `plant/${encodeURIComponent(deviceId)}`;
  if (!onPlants && !onPlant) return;
  clearTimeout(simple.soon);
  simple.soon = setTimeout(() => {
    if (onPlants) loadPlants().catch(() => {});
    // Not while a button waits for the board, or the watering menu is open: drawing the page again would lose it
    else if (!document.querySelector('#plant-page .waiting, #plant-page .water-menu:not(.d-none), #plant-page .care-form:not(.d-none)')) {
      loadPlant(deviceId, simple.fromWall).catch(() => {});
    }
  }, 2000);
}

// ------------------------------------------------------------------ the plants

export async function loadPlants() {
  const [plants, away] = await Promise.all([api('GET', '/api/wall', undefined, { quiet: true }),
    api('GET', '/api/away', undefined, { quiet: true }).catch(() => null)]);
  simple.plants = plants;
  simple.away = away;
  renderPlants();
}

// ------------------------------------------------------------------ going away

const dayText = (t) => new Date(t * 1000).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' });
const awayProblems = (away) => (away && away.until ? away.plants.filter((p) => p.problems.length) : []);

// While away: a line above the plants, to the check in Settings
function awayBanner() {
  const away = simple.away;
  if (!away || !away.until) return null;
  const count = awayProblems(away).length;
  return h('a', { class: `plants-banner away-banner${count ? '' : ' fine'}`, href: '#more' }, icon(count ? 'triangle-alert' : 'check'),
    h('span', {}, h('b', {}, `Away until ${dayText(away.until)}`),
      count ? `: ${count} plant${count === 1 ? '' : 's'} won't make it on ${count === 1 ? 'its' : 'their'} own` : ': every plant should be fine'),
    h('span', { 'aria-hidden': 'true' }, '›'));
}

// Settings' Going away: a date, then what would go wrong before it
async function renderAway() {
  const box = document.getElementById('simple-away');
  if (!box) return;
  const away = await api('GET', '/api/away', undefined, { quiet: true }).catch(() => null);
  simple.away = away;
  const change = !linkView();
  const tomorrow = new Date(Date.now() + 86400000);
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const date = h('input', { class: 'form-control form-control-sm w-auto', type: 'date', min: iso(tomorrow), 'aria-label': 'Back on',
    value: away && away.until ? iso(new Date(away.until * 1000)) : '' });
  const setAway = async (until, button) => {
    await busy(button, () => api('PUT', '/api/away', { until }));
    await renderAway();
  };
  const pick = h('form', { class: 'd-flex flex-wrap gap-2 align-items-center away-form' },
    h('label', { class: 'small' }, 'Back on'), date,
    h('button', { class: 'btn btn-sm btn-primary', type: 'submit' }, away && away.until ? 'Change' : 'Check the plants'),
    away && away.until ? h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button',
      onclick: (e) => setAway(0, e.currentTarget) }, "I'm back") : null);
  pick.onsubmit = (event) => {
    event.preventDefault();
    if (!date.value) return notify('Choose the day you come back', 'warning');
    const [y, m, d] = date.value.split('-').map(Number);
    setAway(new Date(y, m - 1, d, 23, 59).getTime() / 1000, pick.querySelector('[type=submit]'));
  };
  if (!away || !away.until) {
    box.replaceChildren(h('p', { class: 'small text-body-secondary' },
      "Going away? Say when you're back: the app checks each plant's water, tank and battery will last until then."),
    change ? pick : h('p', { class: 'small text-body-secondary' }, 'Not away.'));
    return;
  }
  const problems = awayProblems(away);
  const fine = away.plants.length - problems.length;
  box.replaceChildren(
    h('p', {}, h('b', {}, `Away until ${dayText(away.until)}.`), ' ',
      problems.length ? `${problems.length} plant${problems.length === 1 ? ' needs' : 's need'} something before you go` : 'Every plant should be fine.',
      problems.length && fine ? `; ${fine} should be fine.` : problems.length ? '.' : ''),
    problems.length ? h('ul', { class: 'simple-list mb-3' }, problems.map((p) => h('li', { class: 'warn' }, icon('triangle-alert'),
      h('a', { href: plantHref(p.device_id) }, h('b', {}, title(p)),
        h('div', { class: 'small text-body-secondary' }, p.problems.map((x) => x.text + (x.when ? `, about ${dayText(x.when)}` : '')).join('; ')))))) : null,
    change ? pick : null);
}

// How long its battery lasts, short: "battery ≈ 3 months", "charging", "on USB"; '' when not known
function batteryLasts(p, short = false) {
  if (onUsb(p)) return p.power === 'charging' ? 'charging' : 'on USB';
  const days = p.battery_forecast && p.battery_forecast.days_left;
  if (!has(days)) return '';
  const text = days >= 60 ? `≈ ${Math.round(days / 30)} ${short ? 'mo' : 'months'}` : `≈ ${Math.round(days)} ${short ? 'd' : 'days'}`;
  return short ? text : `battery ${text}`;
}

// ------------------------------------------------------------------ a plant at a glance

// What the plant needs, in a word: {text, tone (ok, soon, dry, off), due (a Water button)}
function plantStatus(p) {
  if (!p.online) return { text: 'Not answering', tone: 'off', due: false };
  if (p.needs_water) return { text: 'Water now', tone: 'dry', due: true };
  const days = p.water_forecast && has(p.water_forecast.days) ? p.water_forecast.days : null;
  if (days !== null && days < 1) return { text: 'Water today', tone: 'soon', due: true };
  if (days !== null && days < 2) return { text: 'Water tomorrow', tone: 'soon', due: false };
  if (!has(p.soil_moisture)) return { text: 'Soil not read', tone: 'off', due: false };
  return { text: 'OK', tone: 'ok', due: false };
}

// The plant's photo in a ring that fills with its soil moisture, a mark at its watering target,
// coloured by what it needs (the soil is what a plant's owner looks at; its battery is below)
function soilRing(p, place) {
  const soil = has(p.soil_moisture) ? Math.max(0, Math.min(100, p.soil_moisture)) : 0;
  const status = plantStatus(p);
  const mark = [];
  if (p.water_target) {
    const angle = (p.water_target / 100) * 2 * Math.PI;  // from the top, clockwise (the ring is turned a quarter)
    const point = (r) => [60 + r * Math.cos(angle), 60 + r * Math.sin(angle)];
    const [x1, y1] = point(46), [x2, y2] = point(63);
    mark.push(svg('line', { class: 'target', x1, y1, x2, y2 }));
  }
  return h('div', { class: `${place} ring-box ring-soil-${status.tone}`,
    title: `Soil ${has(p.soil_moisture) ? `${p.soil_moisture} %` : 'not read'}${p.water_target ? `, water under ${p.water_target} %` : ''}` },
  h('div', { class: 'wall-ring' },
    svg('svg', { class: 'wall-ring-arc', viewBox: '0 0 120 120', 'aria-hidden': 'true' },
      svg('circle', { class: 'track', cx: 60, cy: 60, r: 54, pathLength: 100 }),
      soil > 0 ? svg('circle', { class: 'level', cx: 60, cy: 60, r: 54, pathLength: 100, 'stroke-dasharray': `${soil} 100` }) : null,
      ...mark),
    p.photo ? h('img', { class: 'wall-ring-photo', src: photoUrl(p), alt: '' })
      : h('div', { class: 'wall-ring-photo empty' }, svg('svg', { viewBox: '0 0 512 512' }, svg('use', { href: '#hacoap-glyph' })))));
}

// Water it from its card: its page, with How long? open (not from a view-only link)
function waterButton(p) {
  if (linkView() || !plantStatus(p).due) return null;
  return h('button', { class: 'btn btn-sm btn-primary plant-card-water', type: 'button', onclick: (e) => {
    e.preventDefault();
    e.stopPropagation();
    simple.openWater = true;
    location.hash = plantHref(p.device_id);
  } }, icon('droplet'), ' Water');
}

function plantNote(p) {
  if (!p.online) return 'offline';
  if (p.needs_water) return 'needs water now';
  const care = (p.care || []).find((task) => isDue(task));
  if (care) return `${care.what.toLowerCase()} today`;
  if (p.water_forecast && has(p.water_forecast.days)) return `water ${waterIn(p.water_forecast)}`;
  return p.power === 'charging' ? 'charging' : '';
}

// Under the status word: a care task due, or when it will need water (the word says the rest)
function cardNote(p) {
  if (!p.online) return '';
  const care = (p.care || []).find((task) => isDue(task));
  if (care) return `${care.what.toLowerCase()} today`;
  if (!p.needs_water && p.water_forecast && has(p.water_forecast.days) && p.water_forecast.days >= 2) return `water ${waterIn(p.water_forecast)}`;
  return p.power === 'charging' ? 'charging' : '';
}

function renderPlants() {
  const plants = simple.plants;
  if (plantsLayout() === 'today' && plants.length) {
    renderToday(plants);
    return;
  }
  if (plantsLayout() === 'rooms' && plants.length) {
    renderRooms(plants);
    return;
  }
  document.getElementById('plant-grid').classList.remove('today');
  document.getElementById('plants-banner').replaceChildren(...[awayBanner(), ...plants.filter((p) => p.needs_water).map((p) =>
    h('a', { class: 'plants-banner', href: plantHref(p.device_id) }, icon('droplet'),
      h('span', {}, h('b', {}, title(p)), ' needs water'), h('span', { 'aria-hidden': 'true' }, '›')))].filter(Boolean));
  document.getElementById('plant-grid').replaceChildren(...(plants.length ? plants.map((p) =>
    h('a', { class: `plant-card${p.needs_water ? ' thirsty' : ''}${p.online ? '' : ' offline'}`, href: plantHref(p.device_id) },
      soilRing(p, 'plant-ring'),
      h('div', { class: 'plant-card-name' }, title(p)),
      h('div', { class: 'plant-card-board' }, boardName(p)),
      h('div', { class: 'plant-card-update' }, updateBadge(p.device_id)),  // updating, restarting: its own line (the name above can be cut off)
      h('div', { class: 'plant-card-soil' }, has(p.soil_moisture) ? `${p.soil_moisture} %` : '–', h('small', {}, ' soil')),
      h('div', { class: `plant-status ${plantStatus(p).tone}` }, plantStatus(p).text),
      h('div', { class: 'plant-card-note' }, cardNote(p)),
      waterButton(p),
      batteryLasts(p) ? h('div', { class: `plant-card-battery${onUsb(p) ? ' usb' : has(p.battery) && p.battery <= 20 ? ' low' : ''}`,
        title: 'How long its battery lasts at the pace it went down over two weeks' },
        icon(onUsb(p) ? (p.power === 'charging' ? 'battery-charging' : 'plug') : has(p.battery) && p.battery <= 20 ? 'battery-low' : 'battery-medium'),
        ` ${batteryLasts(p)}`) : null))
    : [h('div', { class: 'simple-empty' }, h('p', {}, 'No plants yet. Find your boards in the advanced view, then give each one a name and a plant.'),
      h('a', { class: 'btn btn-primary', href: '#devices' }, 'Find my boards'))]));
}

// ------------------------------------------------------------------ the Today list

// What to do now, the most urgent first: [{icon, text, note, kind, action}]
export function todayTasks(plants, now = Date.now() / 1000) {
  const tasks = [];
  const name = (p) => title(p);
  for (const p of plants) {
    if (p.needs_water && p.online) {
      tasks.push({ rank: 0, kind: 'water', icon: 'droplets', plant: p, text: `Water ${name(p)}`,
        note: `soil ${p.soil_moisture} %, under ${p.water_target} %${p.waters_itself ? ': it waters itself soon' : ''}` });
    }
    if (p.watering_missed) {
      tasks.push({ rank: 1, kind: 'refill', icon: 'droplet', plant: p, text: `Check ${name(p)}'s water`,
        note: "its soil didn't rise after its last waterings: is its tank empty, or the tube out of the pot?" });
    } else if (p.tank && (p.tank.low || (has(p.tank.days_left) && p.tank.days_left <= 2))) {
      tasks.push({ rank: 1, kind: 'refill', icon: 'droplet', plant: p, text: `Refill ${name(p)}'s tank`,
        note: `about ${p.tank.percent} % full, ${p.tank.left_ml} ml left${tankLasts(p.tank) ? `: ${tankLasts(p.tank)}` : ''}` });
    }
    if (!onUsb(p) && has(p.battery) && p.battery <= 20) {
      tasks.push({ rank: 2, kind: 'charge', icon: 'battery-low', plant: p, text: `Charge ${name(p)}`, note: `battery at ${p.battery} %` });
    }
    if (!p.online) {
      tasks.push({ rank: 3, kind: 'offline', icon: 'triangle-alert', plant: p, text: `Check ${name(p)}`,
        note: p.last_seen ? `not answering since ${ago(p.last_seen)}` : 'never answered' });
    }
    for (const task of (p.care || []).filter((t) => isDue(t, now * 1000))) {
      tasks.push({ rank: 2.5, kind: 'care', icon: 'sprout', plant: p, task, text: `${task.what}: ${name(p)}`,
        note: `${everyText(task)} · ${dueText(task, now * 1000)}` });
    }
    if (!p.needs_water && p.online && p.water_forecast && has(p.water_forecast.days) && p.water_forecast.days <= 1) {
      tasks.push({ rank: 4, kind: 'soon', icon: 'clock', plant: p, text: `${name(p)} needs water ${waterIn(p.water_forecast)}`,
        note: `soil ${p.soil_moisture} %` });
    }
  }
  return tasks.sort((a, b) => a.rank - b.rank);
}

function renderToday(plants) {
  document.getElementById('plants-banner').replaceChildren(...[awayBanner()].filter(Boolean));
  const tasks = todayTasks(plants);
  const view = linkView();
  const action = (task) => {
    const p = task.plant;
    if (task.kind === 'water' && !view) {
      return h('button', { class: 'btn btn-sm btn-primary', type: 'button', onclick: () => {
        simple.openWater = true;  // its page, with How long? open
        location.hash = plantHref(p.device_id);
      } }, 'Water');
    }
    if (task.kind === 'care' && !view) {
      return h('button', { class: 'btn btn-sm btn-outline-primary', type: 'button', onclick: async (e) => {
        await careDone(task.task, e.currentTarget);
        await loadPlants();
      } }, 'Done');
    }
    if (task.kind === 'refill' && p.tank && !view) {
      return h('button', { class: 'btn btn-sm btn-outline-primary', type: 'button', onclick: async (e) => {
        await refillTank(p, e.currentTarget);
        await loadPlants();
      } }, 'Refilled');
    }
    return null;
  };
  const grid = document.getElementById('plant-grid');
  grid.classList.add('today');
  grid.replaceChildren(
    h('h2', { class: 'simple-h' }, 'Today'),
    tasks.length
      ? h('ul', { class: 'simple-list today-list' }, tasks.map((task) => h('li', { class: `today-${task.kind}` }, icon(task.icon),
        h('a', { href: plantHref(task.plant.device_id) }, h('div', {}, task.text), h('div', { class: 'small text-body-secondary' }, task.note)),
        action(task))))
      : h('p', { class: 'today-done' }, icon('check'), ' Nothing to do today: every plant is fine.'),
    h('h2', { class: 'simple-h' }, 'All plants'),
    h('ul', { class: 'plant-rows' }, plants.map((p) => plantRow(p))));
}

// A plant as a row: its name, its soil as a bar with its target marked, its battery
function plantRow(p, note = boardName(p) || plantNote(p)) {
  return h('li', {},
    h('a', { class: `plant-row${p.needs_water ? ' thirsty' : ''}${p.online ? '' : ' offline'}`, href: plantHref(p.device_id) },
      h('div', { class: 'plant-row-name' }, h('b', {}, title(p)), h('span', {}, note),
        h('div', { class: 'plant-row-update' }, updateBadge(p.device_id))),
      h('div', { class: 'plant-row-soil' }, h('span', {}, has(p.soil_moisture) ? `${p.soil_moisture} %` : '–'),
        h('div', { class: 'soil-bar' }, h('i', { style: `width: ${has(p.soil_moisture) ? Math.max(0, Math.min(100, p.soil_moisture)) : 0}%` }),
          p.water_target ? h('b', { style: `left: ${p.water_target}%` }) : null)),
      h('span', { class: 'plant-row-battery', title: 'battery, and how long it lasts' }, has(p.battery)
        ? [icon(p.power === 'charging' ? 'battery-charging' : p.battery <= 20 ? 'battery-low' : 'battery-medium'), ` ${p.battery} %`,
          batteryLasts(p, true) ? h('small', {}, ` · ${batteryLasts(p, true)}`) : null] : '')));
}

// ------------------------------------------------------------------ by room

// The plants by room (their board's location), each room with what needs doing there
export function rooms(plants) {
  const byKey = new Map();
  for (const p of plants) {
    const name = (p.location || '').trim();
    const key = name.toLowerCase();
    if (!byKey.has(key)) byKey.set(key, { name: name || 'No room', none: !name, plants: [] });
    byKey.get(key).plants.push(p);
  }
  return [...byKey.values()].sort((a, b) => (a.none - b.none) || a.name.localeCompare(b.name));
}

// "2 need water · 1 offline", or '' when every plant there is fine
export function roomSummary(room, now = Date.now()) {
  const count = (test) => room.plants.filter(test).length;
  const parts = [
    [count((p) => p.needs_water), (n) => `${n} need${n === 1 ? 's' : ''} water`],
    [count((p) => p.tank && (p.tank.low || p.watering_missed)), (n) => `${n} tank${n === 1 ? '' : 's'} to refill`],
    [count((p) => (p.care || []).some((t) => isDue(t, now))), (n) => `${n} with care due`],
    [count((p) => !onUsb(p) && has(p.battery) && p.battery <= 20), (n) => `${n} low battery`],
    [count((p) => !p.online), (n) => `${n} offline`],
  ];
  return parts.filter(([n]) => n).map(([n, text]) => text(n)).join(' · ');
}

function renderRooms(plants) {
  document.getElementById('plants-banner').replaceChildren(...[awayBanner()].filter(Boolean));
  const grid = document.getElementById('plant-grid');
  grid.classList.add('today');
  grid.replaceChildren(...rooms(plants).map((room) => {
    const summary = roomSummary(room);
    return h('section', { class: `room${room.none ? ' no-room' : ''}` },
      h('h2', { class: 'simple-h room-head' }, h('span', {}, room.name),
        h('span', { class: `room-summary${summary ? ' busy' : ''}` }, summary || `${room.plants.length === 1 ? 'fine' : 'all fine'}`)),
      h('ul', { class: 'plant-rows' }, room.plants.map((p) => plantRow(p, plantNote(p) || boardName(p)))));
  }));
}

// ------------------------------------------------------------------ one plant

export async function loadPlant(id, fromWall) {
  simple.plantId = id;
  simple.fromWall = fromWall;
  const box = document.getElementById('plant-page');
  const details = await api('GET', `/api/devices/${encodeURIComponent(id)}/details?days=7`, undefined, { quiet: true }).catch(() => null);
  if (simple.plantId !== id) return;  // another plant was opened meanwhile
  if (!details) {
    box.replaceChildren(backLink(), h('p', { class: 'text-body-secondary' }, 'There is no such plant.'));
    return;
  }
  renderPlant(details);
}

const backLink = () => (simple.fromWall
  ? h('a', { class: 'plant-back', href: '#wall' }, '← wall display')
  : h('a', { class: 'plant-back', href: '#plants' }, '← Plants'));

// Signal in words: the link margin (the border router's, or worked out from the board's RSSI),
// else its link quality (0 to 3)
function signalWord(link) {
  if (!link) return '–';
  const margin = linkMargin(link);
  const quality = margin !== null ? (margin > 20 ? 3 : margin > 10 ? 2 : margin > 2 ? 1 : 0) : link.link_quality;
  return { 3: 'good', 2: 'fair', 1: 'weak', 0: 'poor' }[quality] || '–';
}

function renderPlant(details) {
  const device = details.device, health = details.health || {};
  const id = device.device_id;
  const name = title(device);
  const target = device.water_target;
  const soil = device.soil_moisture;
  const forecast = health.water_forecast;
  const status = !device.online ? `Offline: last heard ${ago(device.last_seen)}`
    : device.needs_water ? `Needs water now${target ? ` (target ${target} %)` : ''}`
      : target ? (forecast && has(forecast.days) ? `Water ${waterIn(forecast)} (target ${target} %)` : `Waters under ${target} %`)
        : 'No watering target yet (set one in the advanced view)';
  const selfWatering = device.watering_rule && device.watering_rule.on && target
    ? ` · it waters itself (up to ${device.watering_rule.max_per_day} times a day)` : '';
  // Water now: how long (1 to 9 s, the board's last run time marked), then a confirmation
  const waterButton = h('button', { class: 'btn btn-primary water', type: 'button', 'aria-haspopup': 'menu',
    'aria-expanded': 'false', onclick: () => toggleWaterMenu() }, icon('droplets'), ' Water now', icon('chevron-down'));
  const waterMenu = h('div', { class: 'water-menu d-none', role: 'menu', 'aria-label': `How long to water ${name}` },
    h('div', { class: 'water-menu-title' }, 'How long?'),
    h('div', { class: 'water-menu-choices' }, PUMP_SECONDS.map((seconds) => h('button', {
      type: 'button', role: 'menuitem', class: `btn ${seconds === device.pump_s ? 'btn-primary' : 'btn-outline-secondary'}`,
      title: seconds === device.pump_s ? 'Its last run time' : null, onclick: () => water(seconds) }, `${seconds} s`))));
  const closeOutside = (event) => { if (!waterMenu.contains(event.target) && !waterButton.contains(event.target)) toggleWaterMenu(false); };
  const closeOnEscape = (event) => { if (event.key === 'Escape') { toggleWaterMenu(false); waterButton.focus(); } };
  function toggleWaterMenu(open = waterMenu.classList.contains('d-none')) {
    waterMenu.classList.toggle('d-none', !open);
    waterButton.setAttribute('aria-expanded', String(open));
    document.removeEventListener('click', closeOutside, true);
    document.removeEventListener('keydown', closeOnEscape);
    if (open) {
      document.addEventListener('click', closeOutside, true);
      document.addEventListener('keydown', closeOnEscape);
      (waterMenu.querySelector('.btn-primary') || waterMenu.querySelector('button')).focus({ preventScroll: true });
      waterMenu.scrollIntoView({ block: 'nearest', behavior: 'smooth' });  // above the bottom bar (scroll-margin)
    }
  }
  function water(seconds) {
    toggleWaterMenu(false);
    if (!confirm(`Water ${name} for ${seconds} second${seconds === 1 ? '' : 's'}?`)) return;
    waitForBoard(waterButton, async () => {
      const result = await api('POST', devicePath(device, '/pump'), { seconds, on: true });
      startPumping(id, result.duration || seconds);
      return result;
    }, id);
  }
  const link = details.links && details.links.length ? details.links[details.links.length - 1] : null;
  const low = !onUsb(device) && has(device.battery) && device.battery <= 20;
  const fact = (label, value, note, cls = '') => h('div', { class: `plant-fact ${cls}` },
    h('span', {}, label), h('b', {}, value), h('span', {}, note));
  const readings = details.readings || [];
  const points = readings.map((r) => ({ t: r.time, v: r.soil_moisture }));
  const span = points.length ? [{ t: points[0].t, v: target }, { t: points[points.length - 1].t, v: target }] : [];
  document.getElementById('plant-page').replaceChildren(...[  // what it doesn't have is left out
    backLink(),
    h('section', { class: 'plant-hero' },
      soilRing((simple.plants || []).find((x) => x.device_id === device.device_id) || device, 'plant-hero-ring'),  // as its card (with its forecast)
      h('h1', {}, name),
      h('div', { class: 'plant-sub' }, [boardName(device), device.location].filter(Boolean).join(' · '),
        boardName(device) || device.location ? ' · ' : '', h('span', { class: device.online ? 'text-success' : 'text-body-secondary' }, device.online ? 'online' : 'offline'),
        updateBadge(device.device_id)),
      h('div', { class: 'plant-name-actions' },
        h('button', { class: 'btn btn-sm btn-link plant-rename link-action', type: 'button', onclick: () => renamePlant(device) },
          device.plant ? 'Rename' : 'Give it a name'),
        linkMode() ? null : h('button', { class: 'btn btn-sm btn-link plant-rename', type: 'button', onclick: () => moveToRoom(device) },
          device.location ? 'Room' : 'Put it in a room'))),
    h('section', { class: `soil-card${device.needs_water ? ' thirsty' : ''}`, 'data-board': id },
      h('div', { class: 'd-flex align-items-baseline gap-2' }, h('span', { class: 'soil-big' }, has(soil) ? `${soil} %` : '–'),
        h('span', { class: 'small text-body-secondary' }, 'soil moisture')),
      h('div', { class: 'soil-bar' }, h('i', { style: `width: ${has(soil) ? Math.max(0, Math.min(100, soil)) : 0}%` }),
        target ? h('b', { style: `left: ${target}%`, title: `water under ${target} %` }) : null),
      h('div', { class: 'soil-status' }, status + selfWatering),
      h('div', { class: 'soil-actions link-action' },
        waterButton,
        h('button', { class: 'btn btn-outline-secondary beep', type: 'button', title: 'It beeps, so you can find it',
          onclick: (e) => pingDevice(device, e.currentTarget) }, icon('bell-ring'), ' Beep')),
      waterMenu),
    device.tank ? h('section', { class: `tank-row${device.tank.low ? ' low' : ''}` },
      h('div', { class: 'tank-row-text' }, h('span', {}, 'water tank'), h('b', {}, tankText(device.tank)), tankBar(device.tank)),
      h('button', { class: 'btn btn-sm btn-outline-primary link-action', type: 'button', onclick: async (e) => {
        await refillTank(device, e.currentTarget);
        await loadPlant(id, simple.fromWall);
      } }, 'Refilled')) : null,
    device.watering_missed ? h('p', { class: 'tank-missed' }, icon('triangle-alert'),
      " Its soil didn't rise after its last waterings: is its tank empty, or the tube out of the pot?") : null,
    careSection(device, details.care || [], () => loadPlant(id, simple.fromWall).catch(() => {})),
    reportCard(details.watering_report),
    h('section', { class: 'plant-facts' },
      fact('battery', pct(device.battery), onUsb(device) ? powerText(device) : has(device.battery) ? daysText(health.battery_forecast) : '', low ? 'bad' : ''),
      fact('air', has(device.temperature) ? `${device.temperature} °C` : '–', has(device.air_humidity) ? `${device.air_humidity} % humid` : ''),
      fact('signal', signalWord(link), device.last_seen ? `heard ${ago(device.last_seen)}` : '')),
    h('section', { class: 'plant-chart' }, lineChart('Soil, last 7 days', points, { unit: ' %', min: 0, max: 100, color: 'var(--t-cyan)',
      overlays: target ? [{ name: 'target', color: 'var(--t-text-muted)', points: span }] : [], name })),
    h('a', { class: 'plant-advanced', ...(linkMode() ? fullApp(`#device/${encodeURIComponent(id)}`) : { href: `#device/${encodeURIComponent(id)}` }) },
      'Advanced details: firmware, network, log ›')].filter(Boolean));
  showPumping();
  if (simple.openWater) {
    simple.openWater = false;
    toggleWaterMenu(true);
  }
}

// Its waterings over the last 30 days, and whether they work
function reportCard(report) {
  const body = wateringReport(report);
  return body ? h('section', { class: 'care-card report-card' }, h('div', { class: 'care-head' }, h('span', {}, 'watering, last 30 days')), body) : null;
}

// The plant's name (its plant field), from its page
async function renamePlant(device) {
  const value = prompt('What should this plant be called?', device.plant || '');
  if (value === null) return;
  await api('PATCH', devicePath(device), { plant: value.trim() });
  await loadPlant(device.device_id, simple.fromWall);
}

// Its room (its board's location), with the rooms there are as a hint
async function moveToRoom(device) {
  const known = [...new Set(simple.plants.map((p) => (p.location || '').trim()).filter(Boolean))];
  const value = prompt(`Which room is it in?${known.length ? ` (${known.join(', ')})` : ''}`, device.location || '');
  if (value === null) return;
  const typed = value.trim();
  const same = known.find((room) => room.toLowerCase() === typed.toLowerCase());  // "Kitchen" for "kitchen"
  await api('PATCH', devicePath(device), { location: same || typed });
  await loadPlant(device.device_id, simple.fromWall);
}

// ------------------------------------------------------------------ alerts

// The open alerts, and their count on the Alerts tab (also when another tab is shown)
export function renderSimpleAlerts() {
  const alerts = state.alerts || [];
  const badge = document.getElementById('simple-alert-count');
  badge.textContent = alerts.length;
  badge.classList.toggle('d-none', !alerts.length);
  document.getElementById('simple-alerts').replaceChildren(...(alerts.length ? [
    h('ul', { class: 'alert-list boxed' }, alerts.map((a) => alertItem(a, true))),
    alerts.length > 1 ? h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary mt-2 link-action', onclick: dismissAllAlerts },
      `Dismiss all ${alerts.length}`) : null,
  ] : [h('p', { class: 'text-body-secondary' }, 'Nothing needs attention.')]).filter(Boolean));
}

document.addEventListener('hacoap-alerts', renderSimpleAlerts);

const FEED_ICONS = { update: 'upload', alert: 'triangle-alert', parent: 'network', pump: 'droplets', tank: 'droplet', photo: 'camera', build: 'hammer',
  restart: 'power', settings: 'sliders-horizontal', network: 'network', edit: 'tag', ping: 'bell-ring', dismiss: 'x', care: 'sprout' };

// What the plants view's "Recently" shows: what happened to the plants, in plain words. Not the
// alerts (their own list is above), nor the network's and the boards' own events (routers, short
// addresses, restarts, board settings): those are in the advanced view's activity
const PLANT_KINDS = new Set(['pump', 'tank', 'care', 'photo', 'update', 'edit', 'ping']);

async function loadSimpleFeed() {
  const all = await api('GET', '/api/activity-feed?limit=60', undefined, { quiet: true }).catch(() => []);
  const entries = all.filter((e) => PLANT_KINDS.has(e.kind)).slice(0, 15);
  document.getElementById('simple-feed').replaceChildren(entries.length
    ? h('ul', { class: 'simple-list' }, entries.map((e) => h('li', {}, icon(FEED_ICONS[e.kind] || 'activity'),
      h('span', {}, e.device_id ? h('a', { href: plantHref(e.device_id) }, e.text) : e.text, byWhom(e)),
      h('time', {}, ago(e.time)))))
    : h('p', { class: 'text-body-secondary' }, 'Nothing yet.'));
}

// ------------------------------------------------------------------ settings

function renderSimpleMore() {
  const current = document.documentElement.getAttribute('data-theme-choice');
  const themes = [{ id: 'auto', name: 'System' }, ...window.HACOAP_THEMES];
  const row = (title, note, ...actions) => h('li', {}, h('div', {}, h('div', {}, title), note ? h('div', { class: 'small text-body-secondary' }, note) : null),
    h('div', { class: 'd-flex flex-wrap gap-2 justify-content-end flex-grow-0' }, ...actions));
  const notifications = notificationsOn();
  const signOut = document.getElementById('sign-out');
  const layout = plantsLayout();
  const layoutRow = row('Plants as', { today: 'Today: what to do, then a row per plant', rooms: 'Rooms: the plants by room, with what needs doing in each',
    cards: 'Cards: a card per plant' }[layout],
    ...[['cards', 'Cards'], ['today', 'Today list'], ['rooms', 'Rooms']].map(([id, label]) => h('button', {
      class: `btn btn-sm ${id === layout ? 'btn-primary' : 'btn-outline-secondary'}`, type: 'button', 'aria-pressed': String(id === layout),
      onclick: () => { setPlantsLayout(id); renderSimpleMore(); } }, label)));
  if (linkMode()) {
    // A dashboard link: the plants only, so nothing that leads elsewhere
    document.getElementById('simple-more').replaceChildren(
      h('h2', { class: 'simple-h' }, 'View'),
      h('ul', { class: 'simple-list' }, layoutRow,
        row('The full app', 'Devices, network, updates, settings… In a new tab: sign in there once, it’s remembered',
          h('a', { class: 'btn btn-sm btn-outline-secondary', ...fullApp('#dashboard') }, 'Open')),
        row('Wall display', 'Every plant big, for a spare screen', h('a', { class: 'btn btn-sm btn-outline-secondary', href: '#wall' }, 'Open'))),
      h('h2', { class: 'simple-h' }, 'Going away'),
      h('div', { id: 'simple-away' }),
      h('h2', { class: 'simple-h', id: 'simple-firmware' }, 'Firmware'),
      h('div', { id: 'simple-firmware-body' }),
      h('h2', { class: 'simple-h' }, 'Colours'),
      h('div', { class: 'theme-pick' }, themes.map((t) => h('button', {
        class: `btn btn-sm ${t.id === current ? 'btn-primary' : 'btn-outline-secondary'}`, type: 'button', 'aria-pressed': String(t.id === current),
        onclick: () => { setTheme(t.id); renderSimpleMore(); } }, t.name))),
      h('p', { class: 'small text-body-secondary mt-3' }, 'Opened with a dashboard link: the plants only. The rest of the app opens on its ',
        'computer, or after signing in on a network it allows.'));
    renderAway().catch(() => {});
    renderSimpleFirmware();
    loadNewBuild().catch(() => {});
    return;
  }
  document.getElementById('simple-more').replaceChildren(
    h('h2', { class: 'simple-h' }, 'View'),
    h('ul', { class: 'simple-list' }, layoutRow,
      row('Simple or advanced', 'Advanced is the whole tool: devices, network, updates, builds, console…',
        h('a', { class: 'btn btn-sm btn-outline-secondary', href: '#dashboard' }, 'Advanced view')),
      row('Wall display', 'Every plant big, for a spare screen', h('a', { class: 'btn btn-sm btn-outline-secondary', href: '#wall' }, 'Open')),
      row('Weekly summary', 'To read or print', h('a', { class: 'btn btn-sm btn-outline-secondary', href: '#summary' }, 'Open'))),
    h('h2', { class: 'simple-h' }, 'Going away'),
    h('div', { id: 'simple-away' }),
    h('h2', { class: 'simple-h', id: 'simple-firmware' }, 'Firmware'),
    h('div', { id: 'simple-firmware-body' }),
    h('h2', { class: 'simple-h' }, 'Notifications'),
    h('ul', { class: 'simple-list' },
      row('Alerts pop up on this device', notifications ? 'On, in this browser' : 'Off',
        h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button', onclick: async () => { await toggleNotifications(); renderSimpleMore(); } },
          notifications ? 'Turn off' : 'Turn on'))),
    h('h2', { class: 'simple-h' }, 'Colours'),
    h('div', { class: 'theme-pick' }, themes.map((t) => h('button', {
      class: `btn btn-sm ${t.id === current ? 'btn-primary' : 'btn-outline-secondary'}`, type: 'button', 'aria-pressed': String(t.id === current),
      onclick: () => { setTheme(t.id); renderSimpleMore(); } }, t.name))),
    h('h2', { class: 'simple-h' }, 'Everything else'),
    h('ul', { class: 'simple-list' },
      row('All the settings', 'Watering targets, the border router, backups, Home Assistant…',
        h('a', { class: 'btn btn-sm btn-outline-secondary', href: '#settings' }, 'Open')),
      // Signed in from another network (remote access): the advanced view's sign-out button, here too
      signOut.classList.contains('d-none') ? null : row('Signed in from another network', 'This device stays signed in until you sign it out',
        h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button', onclick: () => signOut.click() }, 'Sign out'))));
  renderAway().catch(() => {});
  renderSimpleFirmware();
  loadNewBuild().catch(() => {});
}

// Settings -> Firmware: the boards not on the newest firmware and Update, or the update running
// (each board's progress, Cancel); drawn again at each update event and each new build
function renderSimpleFirmware() {
  const body = document.getElementById('simple-firmware-body');
  if (body) body.replaceChildren(firmwareSection());
}

document.addEventListener('hacoap-firmware', renderSimpleFirmware);
