// The Network tab, extras: rooms as zones (from each plant's room), both ways of each link, how busy
// each link is, a radar sweep, a route between any two nodes, and the map saved as a picture.
// Like netlive.js, nothing here asks a board for anything: it draws what the app already knows.

import { closeButton, h, notify, state, svg } from './core.js';
import { AVATAR_R, applyFocus, calmMotion, linkKey, linkPath, meshTree, net, nodeLabel, qualityColors, redrawNetwork,
  showLinkDetails, shownTopology } from './network.js';
import { belowToolbar } from './netplus.js';

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const known = (v) => v !== null && v !== undefined;

// ------------------------------------------------------------------ rooms

const ROOM_TONES = ['cyan', 'magenta', 'yellow', 'green', 'blue', 'orange'];

// A room's colour, the same each time for the same name
function roomTone(name) {
  let hash = 0;
  for (const c of name.toLowerCase()) hash = (hash * 31 + c.charCodeAt(0)) >>> 0;
  return ROOM_TONES[hash % ROOM_TONES.length];
}

// Your boards by the room their plant is in (its page, or Set up the plants): [{name, ids}]
export function roomsOf(topology) {
  const rooms = new Map();
  for (const node of topology.nodes) {
    const device = node.device_id ? state.devices.get(node.device_id) : null;
    const room = ((device && device.location) || '').trim();
    if (!room) continue;
    if (!rooms.has(room.toLowerCase())) rooms.set(room.toLowerCase(), { name: room, ids: [] });
    rooms.get(room.toLowerCase()).ids.push(String(node.id));
  }
  return [...rooms.values()];
}

// The smallest convex outline around the points (Andrew's monotone chain)
function convexHull(points) {
  const p = [...points].sort((a, b) => a.x - b.x || a.y - b.y);
  if (p.length < 3) return p;
  const cross = (o, a, b) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
  const lower = [], upper = [];
  for (const q of p) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], q) <= 0) lower.pop();
    lower.push(q);
  }
  for (const q of [...p].reverse()) {
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], q) <= 0) upper.pop();
    upper.push(q);
  }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}

// Each room as a soft shape around its boards, with its name: drawn under the links. pointOf(id)
// gives a node's place ({x, y}) or null. The layer's redraw() follows nodes that moved.
export function roomsLayer(topology, pointOf, pad = 46) {
  const layer = svg('g', { class: 'rooms', 'aria-hidden': 'true' });
  layer.redraw = () => {
    layer.replaceChildren(...roomsOf(topology).map((room) => {
      const points = room.ids.map(pointOf).filter(Boolean);
      if (!points.length) return null;
      const hull = convexHull(points);
      const d = hull.length === 1 ? `M${hull[0].x},${hull[0].y} l0.01,0` : `M${hull.map((q) => `${q.x},${q.y}`).join(' L')} Z`;
      const xs = points.map((q) => q.x);
      return svg('g', { class: `room tone-${roomTone(room.name)}` },
        svg('g', { class: 'room-blob' }, svg('path', { d, 'stroke-width': pad * 2 })),
        // Its name just above its zone, clear of the boards inside
        svg('text', { class: 'room-label', x: (Math.min(...xs) + Math.max(...xs)) / 2, y: Math.min(...points.map((q) => q.y)) - pad - 5,
          'text-anchor': 'middle' }, room.name));
    }).filter(Boolean));
  };
  layer.redraw();
  return layer;
}

// ------------------------------------------------------------------ both ways of a link

const rssiMargin = (rssi) => (known(rssi) ? Math.max(0, rssi + 100) : null);  // the nRF52840's noise floor, -100 dBm
const marginQuality = (margin) => (margin > 20 ? 3 : margin > 10 ? 2 : margin > 2 ? 1 : 0);
const side = (margin, quality) => ({ margin: known(margin) ? margin : null,
  quality: known(margin) ? marginQuality(margin) : known(quality) ? quality : null });

// How well each end hears the other: {[id]: {margin, quality}} for the link's two ends, and whether
// it's lopsided (one end hears the other much better than the other way round: an antenna or a
// placement problem, or a noisy spot by one of them). Router to router: each router's own report.
// A board and its parent: the parent's (the border router's reading) and the board's own (its 'diag').
export function bothWays(link, topology) {
  const a = String(link.a), b = String(link.b);
  const hears = {};
  if (link.kind === 'mesh') {
    hears[a] = side(link.link_margin ?? rssiMargin(link.average_rssi), link.link_quality_in);
    hears[b] = side(link.link_margin_back ?? rssiMargin(link.average_rssi_back), link.link_quality_out);
  } else {  // a child (a) and its parent router (b)
    const child = meshTree(topology).byId.get(a);
    const device = child && child.device_id ? state.devices.get(child.device_id) : null;
    hears[b] = link.from_board ? side(null, null) : side(link.link_margin ?? rssiMargin(link.average_rssi), link.link_quality_in);
    hears[a] = device && known(device.parent_rssi) ? side(rssiMargin(device.parent_rssi), device.link_quality)
      : link.from_board ? side(rssiMargin(link.average_rssi), link.link_quality_in) : side(null, null);
  }
  const [x, y] = [hears[a], hears[b]];
  // A board's own reading and its parent's are taken at different times: a wider margin for those
  const lopsided = known(x.margin) && known(y.margin) ? Math.abs(x.margin - y.margin) >= (link.kind === 'mesh' ? 10 : 14)
    : known(x.quality) && known(y.quality) ? Math.abs(x.quality - y.quality) >= 2 : false;
  return { hears, lopsided };
}

// A board whose link is one-sided (the app's check: it hears its parent much less well than it's
// heard, so messages to it get lost), marked on its link whether or not both ways are shown
function oneSidedMark(s, topology) {
  if (s.link.kind !== 'child') return null;
  const child = meshTree(topology).byId.get(String(s.link.a));
  const device = child && child.device_id ? state.devices.get(child.device_id) : null;
  const link = device ? device.one_sided : null;
  if (!link) return null;
  const ways = known(link.hears_db) ? `it hears its parent at ${link.hears_db} dB of margin, its parent hears it at ${link.heard_db} dB`
    : `link quality ${link.hears_lq} of 3 one way, ${link.heard_lq} the other`;
  return svg('g', { class: 'link-odd one-sided', onclick: () => showLinkDetails(s) },
    svg('circle', { r: 7 }), svg('text', { y: 3.5, 'text-anchor': 'middle' }, '≠'),
    svg('title', {}, `One-sided: ${ways}. Messages to it get lost (updates stall). Click for both ways.`));
}

const heardText = (view) => (known(view.margin) ? `${view.margin} dB` : known(view.quality) ? `link quality ${view.quality} of 3` : 'not measured');

// The app's own check (over the last network readings): a board that hears its parent too little
function oneSidedNote(spring, topology) {
  if (spring.link.kind !== 'child') return null;
  const child = meshTree(topology).byId.get(String(spring.link.a));
  const device = child && child.device_id ? state.devices.get(child.device_id) : null;
  if (!device || !device.one_sided) return null;
  return h('div', { class: 'small text-warning mt-1' }, 'One-sided: this board hears its parent much less well than its parent ',
    'hears it, so messages to it get lost (updates stall, reads time out). Raise the parent’s transmit power, or put a ',
    'router closer (the alert says how).');
}

// In a link's details: how well each end hears the other
export function twoWayDetails(spring) {
  const topology = shownTopology();
  if (!topology) return null;
  const { hears, lopsided } = bothWays(spring.link, topology);
  const [a, b] = [spring.a, spring.b];
  const row = (listener, speaker) => h('li', {}, h('span', { class: `way-dot q${hears[listener.id].quality ?? 'n'}` }),
    `${nodeLabel(listener.node)} hears ${nodeLabel(speaker.node)}: ${heardText(hears[listener.id])}`);
  return h('div', { class: 'mt-2' }, h('b', {}, 'Both ways'),
    h('ul', { class: 'list-unstyled net-links mb-0' }, row(b, a), row(a, b)),
    lopsided ? h('div', { class: 'small text-warning' }, 'Lopsided: one end hears the other much better than the other way round. ',
      'Usually an antenna, a board lying flat or behind metal, or noise next to one of them.') : null,
    oneSidedNote(spring, topology));
}

// ------------------------------------------------------------------ how busy each link is

// The boards whose way to the border router goes through each link: {key: count}
function boardsBehind(topology) {
  const { towards } = meshTree(topology);
  const counts = new Map();
  for (const node of topology.nodes.filter((n) => n.device_id)) {
    const seen = new Set();
    let at = String(node.id);
    while (towards.has(at) && !seen.has(at)) {
      seen.add(at);
      const next = towards.get(at);
      const key = linkKey(at, next);
      counts.set(key, (counts.get(key) || 0) + 1);
      at = next;
    }
  }
  return counts;
}

// A link's load: the router's own count of what it sent and received (per minute), from the
// border router's command line; else how many boards talk through it
function linkLoad(spring, behind) {
  const radio = !spring.a.node.parent && spring.a.node.radio;
  const perMinute = radio && radio.window_s ? ((radio.sent + radio.received) / radio.window_s) * 60 : null;
  const boards = behind.get(spring.key) || 0;
  return { load: perMinute !== null ? perMinute / 6 : boards, perMinute, boards };
}

// ------------------------------------------------------------------ the mesh's extras

const SWEEP_S = 8;  // the radar beam's turn

export const radarOn = () => (net.radar || net.radarWall) && !calmMotion();

// After the mesh is drawn (before its nodes are placed): the rooms, the two-way lines, the busy
// links' flow, the radar. afterPlace() puts them where the nodes are.
export function decorateMesh(drawing, layout) {
  const topology = shownTopology();
  if (!topology) return;
  const links = drawing.querySelector('g.links');
  layout.rooms = net.rooms ? roomsLayer(topology, (id) => layout.byId.get(id) || null) : null;
  if (layout.rooms) links.before(layout.rooms);
  drawing.classList.toggle('two-way', !!net.twoWay);
  const behind = boardsBehind(topology);
  for (const s of layout.springs) {
    if (net.twoWay) {
      const ways = bothWays(s.link, topology);
      const tone = (id) => { const q = ways.hears[id].quality; return q === null ? 'var(--t-text-muted)' : qualityColors[q]; };
      // Left of a → b: what a sends, as b hears it; the other line the way back
      s.ways = [[s.a, s.b], [s.b, s.a]].map(([from, to]) => svg('path', { class: 'link-way', style: `stroke: ${tone(to.id)}` },
        svg('title', {}, `${nodeLabel(from.node)} → ${nodeLabel(to.node)}: ${nodeLabel(to.node)} hears it, ${heardText(ways.hears[to.id])}`)));
      s.odd = ways.lopsided ? svg('g', { class: 'link-odd' }, svg('circle', { r: 7 }), svg('text', { y: 3.5, 'text-anchor': 'middle' }, '≠'),
        svg('title', {}, 'Lopsided: one end hears the other much better than the other way round (click the link)')) : null;
      s.path.parentNode.append(...s.ways, ...(s.odd ? [s.odd] : []));
    } else {
      s.ways = null;
      s.odd = oneSidedMark(s, topology);
      if (s.odd) s.path.parentNode.append(s.odd);
    }
    if (s.flow && net.busyLinks !== false) {
      const { load, perMinute, boards } = linkLoad(s, behind);
      const level = Math.log2(1 + load);
      s.flow.style.setProperty('--gap', `${clamp(16 - 2.6 * level, 5, 16).toFixed(1)}px`);
      s.flow.style.setProperty('--flow', `${clamp(2.2 - 0.35 * level, 0.55, 2.2).toFixed(2)}s`);
      const title = s.hit.querySelector('title');
      if (title) {
        title.textContent = `${s.text}${perMinute !== null ? ` · about ${Math.round(perMinute)} messages a minute at ${nodeLabel(s.a.node)}`
          : boards ? ` · ${boards} board${boards === 1 ? '' : 's'} talk through it` : ''}`;
      }
    }
  }
  if (radarOn() && layout.center) {
    const reach = Math.max(200, ...layout.nodes.map((n) => Math.hypot(n.x - layout.center.x, n.y - layout.center.y))) + 140;
    const slice = (from, to, opacity) => {
      const p = (deg) => `${(Math.cos((deg * Math.PI) / 180) * reach).toFixed(1)},${(Math.sin((deg * Math.PI) / 180) * reach).toFixed(1)}`;
      return svg('path', { d: `M0,0 L${p(from)} A${reach},${reach} 0 0 1 ${p(to)} Z`, class: 'radar-slice', style: `opacity:${opacity}` });
    };
    layout.radar = svg('g', { class: 'radar', 'aria-hidden': 'true' },
      ...[1, 2, 3].map((i) => svg('circle', { r: (reach * i) / 3, class: 'radar-ring' })),
      // Turning around the border router: an SVG rotation turns about this group's own 0,0
      svg('g', { class: 'radar-beam' },
        ...[0, 1, 2, 3, 4, 5].map((i) => slice(-(i + 1) * 7, -i * 7, (0.34 * (6 - i)) / 6)),
        svg('line', { x1: 0, y1: 0, x2: reach, y2: 0, class: 'radar-edge' }),
        svg('animateTransform', { attributeName: 'transform', type: 'rotate', from: '0', to: '360', dur: `${SWEEP_S}s`,
          repeatCount: 'indefinite' })));
    (layout.rooms || links).before(layout.radar);
    const window_ = ((state.status && state.status.settings && state.status.settings.online_minutes) || 60) * 60;
    for (const n of layout.nodes) {
      if (n === layout.center) continue;
      const device = n.node.device_id ? state.devices.get(n.node.device_id) : null;
      // How bright it lights up: a board by how recently it was heard (dark once offline), a router half
      const age = device && device.last_seen ? Date.now() / 1000 - device.last_seen : null;
      const fresh = !device ? 0.5 : !device.online || age === null ? 0 : clamp(1 - age / window_, 0.25, 1);
      n.group.classList.toggle('radar-dark', !!device && fresh === 0);
      if (!fresh) continue;
      n.blip = svg('circle', { r: n.node.device_id ? AVATAR_R + 10 : 22, class: 'radar-blip', style: `--fresh:${fresh.toFixed(2)}; --sweep:${SWEEP_S}s` });
      n.group.prepend(n.blip);
    }
  }
}

// Each time the mesh's nodes are placed (drawn, gliding, dragged): the extras follow them
export function afterPlace() {
  const layout = net.layout;
  if (!layout) return;
  if (layout.rooms) layout.rooms.redraw();
  for (const s of layout.springs) {
    if (!s.ways && !s.odd) continue;
    const dx = s.b.x - s.a.x, dy = s.b.y - s.a.y, length = Math.hypot(dx, dy) || 1;
    const off = (k) => ({ x: (-dy / length) * k, y: (dx / length) * k });
    const bend = s.link.kind === 'mesh' ? 0.06 : 0.12;
    const shifted = (from, to, k) => linkPath({ x: from.x + off(k).x, y: from.y + off(k).y }, { x: to.x + off(k).x, y: to.y + off(k).y }, bend);
    if (s.ways) {
      s.ways[0].setAttribute('d', shifted(s.a, s.b, -2.6));
      s.ways[1].setAttribute('d', shifted(s.a, s.b, 2.6));
    }
    if (s.odd) {  // the curve's middle
      const cx = (s.a.x + s.b.x) / 2 - dy * bend, cy = (s.a.y + s.b.y) / 2 + dx * bend;
      s.odd.setAttribute('transform', `translate(${0.25 * s.a.x + 0.5 * cx + 0.25 * s.b.x},${0.25 * s.a.y + 0.5 * cy + 0.25 * s.b.y})`);
    }
  }
  if (layout.radar && layout.center) {
    layout.radar.setAttribute('transform', `translate(${layout.center.x},${layout.center.y})`);
    // Each node lights up as the beam passes it: the beam turns clockwise from pointing right
    for (const n of layout.nodes) {
      if (!n.blip) continue;
      const angle = ((Math.atan2(n.y - layout.center.y, n.x - layout.center.x) * 180) / Math.PI + 360) % 360;
      n.blip.style.animationDelay = `${((angle / 360) * SWEEP_S).toFixed(2)}s`;
    }
  }
}

// ------------------------------------------------------------------ a route between two nodes

// The way between two nodes: up to its router (a child's parent), the fewest hops between the
// routers over router-to-router links, then down. {ids: [...], hops: [{from, to, link}]} or null.
export function routeBetween(topology, fromId, toId) {
  const tree = meshTree(topology);
  const routerOf = (id) => { const node = tree.byId.get(id); return node && node.parent !== null && node.parent !== undefined ? String(node.parent) : id; };
  const start = routerOf(fromId), end = routerOf(toId);
  const neighbours = new Map();
  for (const link of topology.links.filter((l) => l.kind === 'mesh')) {
    const a = String(link.a), b = String(link.b);
    if (!neighbours.has(a)) neighbours.set(a, []);
    if (!neighbours.has(b)) neighbours.set(b, []);
    neighbours.get(a).push(b);
    neighbours.get(b).push(a);
  }
  const before = new Map([[start, null]]);
  const queue = [start];
  while (queue.length && !before.has(end)) {
    const at = queue.shift();
    for (const next of neighbours.get(at) || []) {
      if (!before.has(next)) { before.set(next, at); queue.push(next); }
    }
  }
  if (!before.has(end)) return null;
  const routers = [];
  for (let at = end; at !== null; at = before.get(at)) routers.unshift(at);
  const ids = [...(start !== fromId ? [fromId] : []), ...routers, ...(end !== toId ? [toId] : [])];
  const hops = ids.slice(1).map((to, i) => ({ from: ids[i], to, link: tree.linkOf(ids[i], to) }));
  return { ids, hops };
}

function routeHopText(hop, topology) {
  if (!hop.link) return { margin: null, text: 'no link known' };
  const { hears } = bothWays(hop.link, topology);
  const listener = hears[hop.to];  // the message goes from → to: how well 'to' hears it
  const value = known(listener.margin) ? listener.margin : known(listener.quality) ? listener.quality * 10 : null;
  return { value, text: heardText(listener) };
}

export function routePick(id) {
  if (!net.route) return;
  if (!net.route.from || net.route.to) net.route = { from: id, to: null };
  else if (id !== net.route.from) net.route.to = id;
  renderRouteNote();
  applyFocus();
}

// The highlight of the route on every view (with applyFocus)
export function markRoute() {
  const topology = shownTopology();
  const route = net.route && net.route.from && net.route.to && topology ? routeBetween(topology, net.route.from, net.route.to) : null;
  const ids = new Set(route ? route.ids : net.route && net.route.from ? [net.route.from] : []);
  const keys = new Set(route ? route.hops.map((hop) => linkKey(hop.from, hop.to)) : []);
  for (const root of document.querySelectorAll('#network-canvas > svg, #tree-view > svg, #floorplan svg.plan')) {
    root.classList.toggle('routing', !!route);
    for (const el of root.querySelectorAll('[data-node]')) el.classList.toggle('on-route', ids.has(el.dataset.node));
    for (const el of root.querySelectorAll('[data-key]')) el.classList.toggle('on-route', keys.has(el.dataset.key));
  }
}

function renderRouteNote() {
  const wrap = document.getElementById('map-wrap');
  let box = document.getElementById('route-note');
  if (!net.route) { box?.remove(); return; }
  if (!box) {
    box = h('div', { class: 'what-if-note route-note', id: 'route-note', role: 'dialog', 'aria-label': 'Route' });
    wrap.append(box);
  }
  belowToolbar(box);
  const topology = shownTopology();
  const tree = topology && meshTree(topology);
  const name = (id) => (tree && tree.byId.get(id) ? nodeLabel(tree.byId.get(id)) : '?');
  const close = closeButton(() => setToggle('route-toggle', false), 'Close the route');
  if (!topology || !net.route.from) {
    box.replaceChildren(close, h('b', {}, 'Route'), ' Click a node to start from.');
    return;
  }
  if (!net.route.to) {
    box.replaceChildren(close, h('b', {}, 'Route'), ` from ${name(net.route.from)}: now click where to.`);
    return;
  }
  const route = routeBetween(topology, net.route.from, net.route.to);
  if (!route) {
    box.replaceChildren(close, h('b', {}, 'Route'), ` No way between ${name(net.route.from)} and ${name(net.route.to)} on this reading.`);
    return;
  }
  const steps = route.hops.map((hop) => ({ hop, ...routeHopText(hop, topology) }));
  const measured = steps.filter((s) => s.value !== null);
  const weakest = measured.length ? measured.reduce((a, b) => (b.value < a.value ? b : a)) : null;
  box.replaceChildren(close, h('b', {}, `${name(net.route.from)} → ${name(net.route.to)}`),
    ` · ${route.hops.length} hop${route.hops.length === 1 ? '' : 's'}`,
    h('ol', { class: 'route-steps' }, steps.map((s) => h('li', { class: s === weakest && measured.length > 1 ? 'weak' : '' },
      `${name(s.hop.from)} → ${name(s.hop.to)}`, h('span', { class: 'text-body-secondary' }, ` · ${s.text}`)))),
    weakest && measured.length > 1 ? h('div', { class: 'small' }, `Weakest step: ${name(weakest.hop.from)} → ${name(weakest.hop.to)}.`) : null,
    h('div', { class: 'small text-body-secondary' }, 'How well each step\'s receiver hears it. Click another node to start again.'));
}

// ------------------------------------------------------------------ the map as a picture

// The style each element is drawn with, written onto it: the picture doesn't have the page's stylesheet
const DRAWN = ['fill', 'fill-opacity', 'stroke', 'stroke-width', 'stroke-opacity', 'stroke-dasharray', 'stroke-linecap',
  'stroke-linejoin', 'opacity', 'font-family', 'font-size', 'font-weight', 'letter-spacing', 'paint-order', 'text-anchor',
  'dominant-baseline', 'visibility'];
const MOVING = '.heartbeat, .traffic-dot, .radar-blip, .rtt-bubble, .link-flow, .radar-beam, .select-ring, .zoom-controls';

async function asDataUrl(url) {
  const blob = await (await fetch(url)).blob();
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.readAsDataURL(blob);
  });
}

function download(blob, name) {
  const a = h('a', { href: URL.createObjectURL(blob), download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

// The map on screen (the view and zoom shown) as an SVG or a PNG to save: what's moving left out,
// photos and icons inside, with the date
export async function saveMapPicture(kind) {
  const selector = { tree: '#tree-view > svg', floorplan: '#floorplan svg.plan' }[net.view] || '#network-canvas > svg';
  const original = document.querySelector(selector);
  if (!original) return notify('Nothing to save: read the network first', 'warning');
  const copy = original.cloneNode(true);
  const from = [original, ...original.querySelectorAll('*')], to = [copy, ...copy.querySelectorAll('*')];
  from.forEach((el, i) => {
    const style = getComputedStyle(el);
    if (style.display === 'none') { to[i].setAttribute('data-gone', ''); return; }
    to[i].setAttribute('style', DRAWN.map((p) => `${p}:${style.getPropertyValue(p)}`).join(';'));
  });
  copy.querySelectorAll(`[data-gone], ${MOVING}`).forEach((el) => el.remove());
  // The icons it uses, from the page's sprite
  const defs = svg('defs', {});
  const wanted = new Set([...copy.querySelectorAll('use')].map((u) => (u.getAttribute('href') || '').slice(1)).filter(Boolean));
  for (const id of wanted) { const symbol = document.getElementById(id); if (symbol) defs.append(symbol.cloneNode(true)); }
  copy.prepend(defs);
  await Promise.all([...copy.querySelectorAll('image')].map(async (image) => {
    try { image.setAttribute('href', await asDataUrl(image.getAttribute('href'))); } catch (error) { image.remove(); }
  }));
  const [x, y, w, hgt] = (copy.getAttribute('viewBox') || '0 0 800 500').split(/\s+/).map(Number);
  const background = getComputedStyle(document.getElementById('map-wrap')).backgroundColor || getComputedStyle(document.body).backgroundColor;
  const text = getComputedStyle(document.body).color;
  copy.prepend(svg('rect', { x, y, width: w, height: hgt, style: `fill:${background}` }));
  copy.append(svg('text', { x: x + w * 0.015, y: y + hgt * 0.975, style: `fill:${text};opacity:.6;font: ${Math.max(10, w / 70)}px sans-serif` },
    `ha-coap network · ${net.view === 'floorplan' ? 'floor plan' : net.view} · ${new Date().toLocaleString()}`));
  const width = 2000, height = Math.round((width * hgt) / w);
  copy.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
  copy.setAttribute('xmlns:xlink', 'http://www.w3.org/1999/xlink');
  copy.setAttribute('width', width);
  copy.setAttribute('height', height);
  copy.removeAttribute('class');
  const source = new XMLSerializer().serializeToString(copy);
  const name = `ha-coap-network-${new Date().toISOString().slice(0, 10)}`;
  if (kind === 'svg') return download(new Blob([source], { type: 'image/svg+xml' }), `${name}.svg`);
  const image = new Image();
  image.src = URL.createObjectURL(new Blob([source], { type: 'image/svg+xml' }));
  await image.decode();
  const canvas = h('canvas', { width, height });
  canvas.getContext('2d').drawImage(image, 0, 0, width, height);
  URL.revokeObjectURL(image.src);
  canvas.toBlob((blob) => download(blob, `${name}.png`), 'image/png');
}

// ------------------------------------------------------------------ the map, bigger

// The map filling the screen: its own full screen (the toolbar, legend and details with it), or,
// where a page can't (an iPhone), the whole window. Redrawn to the new size each way.
function setMapBig(on) {
  const wrap = document.getElementById('map-wrap');
  const button = document.getElementById('map-expand');
  if (on === wrap.classList.contains('map-big')) return;
  wrap.classList.toggle('map-big', on);
  document.body.classList.toggle('map-big-open', on);
  button.setAttribute('aria-pressed', on ? 'true' : 'false');
  button.querySelector('use').setAttribute('href', on ? '#i-minimize' : '#i-maximize');
  button.querySelector('span').textContent = on ? 'smaller' : 'full screen';
  try {
    if (on && wrap.requestFullscreen) wrap.requestFullscreen().catch(() => {});
    else if (!on && document.fullscreenElement === wrap) document.exitFullscreen().catch(() => {});
  } catch (error) { /* the whole window then */ }
  for (const key of ['mesh', 'tree', 'floorplan', 'floorplan3d']) net.zoom[key] = null;  // fit the new size
  setTimeout(redrawNetwork, 120);
}

// ------------------------------------------------------------------ the switches

function setToggle(id, on) {
  const toggle = document.getElementById(id);
  if (!toggle || toggle.checked === on) return;
  toggle.checked = on;
  toggle.dispatchEvent(new Event('change'));
}

const SWITCHES = [  // [toggle, net's field, remembered as, on at first]
  ['rooms-toggle', 'rooms', 'hacoap-map-rooms', true],
  ['twoway-toggle', 'twoWay', 'hacoap-map-twoway', false],
  ['busy-toggle', 'busyLinks', 'hacoap-map-busy', true],
  ['radar-toggle', 'radar', 'hacoap-map-radar', false],
  ['tilt-toggle', 'tilt', 'hacoap-map-tilt', false],
];

export function initNetExtra() {
  for (const [id, field, key, first] of SWITCHES) {
    const toggle = document.getElementById(id);
    let on = first;
    try { const kept = localStorage.getItem(key); if (kept !== null) on = kept === '1'; } catch (error) { /* the default */ }
    net[field] = on;
    toggle.checked = on;
    toggle.addEventListener('change', () => {
      net[field] = toggle.checked;
      try { localStorage.setItem(key, toggle.checked ? '1' : '0'); } catch (error) { /* not remembered */ }
      redrawNetwork();
    });
  }
  const route = document.getElementById('route-toggle');
  route.addEventListener('change', () => {
    net.route = route.checked ? { from: net.selected || null, to: null } : null;
    renderRouteNote();
    applyFocus();
  });
  document.getElementById('map-save-png').addEventListener('click', () => saveMapPicture('png').catch((e) => notify(`Not saved: ${e.message}`, 'danger')));
  document.getElementById('map-save-svg').addEventListener('click', () => saveMapPicture('svg').catch((e) => notify(`Not saved: ${e.message}`, 'danger')));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && net.route) setToggle('route-toggle', false);
    else if (event.key === 'Escape' && document.getElementById('map-wrap').classList.contains('map-big')) setMapBig(false);
  });
  document.getElementById('map-expand').addEventListener('click', () =>
    setMapBig(!document.getElementById('map-wrap').classList.contains('map-big')));
  document.getElementById('map-exit').addEventListener('click', () => setMapBig(false));
  // Read the network and ping all, in full screen: the page's own buttons (hidden behind it),
  // busy while theirs are
  for (const [id, pageId] of [['map-read', 'network-refresh'], ['map-ping', 'net-ping-all']]) {
    const button = document.getElementById(id);
    const original = document.getElementById(pageId);
    button.addEventListener('click', () => { if (!original.disabled) original.click(); });
    new MutationObserver(() => { button.disabled = original.disabled; })
      .observe(original, { attributes: true, attributeFilter: ['disabled'] });
  }
  // Leaving the browser's full screen (Esc, F11...) makes it smaller too
  document.addEventListener('fullscreenchange', () => {
    if (!document.fullscreenElement && document.getElementById('map-wrap').classList.contains('map-big')) setMapBig(false);
  });
  window.addEventListener('resize', () => { const box = document.getElementById('route-note'); if (box) belowToolbar(box); });
}
