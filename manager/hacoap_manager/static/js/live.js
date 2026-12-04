// Live events from the app, the status bar, and the app's status.

import { refreshGrafanaCards } from './grafana.js';
import { api, h, linkMode, notify, state, withKey } from './core.js';
import { currentRoute } from './tabs.js';
import { loadAlerts, loadDashboard, onAlert } from './dashboard.js';
import { loadDevices, refreshDevicePanel, removing, renderDevices, renderUpdateBadges } from './devices.js';
import { pulse } from './motion.js';
import { loadHistory, loadJobs, renderJobs } from './updates.js';
import { loadNetwork, net, onUpdateStates, pulseBoard, showNodeDetails } from './network.js';
import { trafficPulse, updateTraffic } from './netlive.js';
import { onlineLine, trafficLine } from './netplus.js';
import { loadWallSoon } from './pages.js';
import { onBuild, onBuildLog, onSetup, onSetupLog } from './builds.js';
import { onConsoleLine, onConsoleState } from './console.js';
import { renderDevicePhoto, renderDeviceStatus, updateDeviceControls } from './device.js';
import { refreshSimple } from './simple.js';
import { borderRouterChanged } from './borderrouter.js';
import { loadNewBuild, renderNewBuild } from './newbuild.js';

// ------------------------------------------------------------------ live events

export function connectEvents(delay = 1000) {
  const indicator = document.getElementById('connection');
  // wss from the secure address (a page over HTTPS may not open a plain ws one)
  const socket = new WebSocket(withKey(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/events?v=${PAGE_VERSION}`));
  socket.addEventListener('open', () => {
    indicator.className = 'live';
    indicator.title = 'Connected to the app';
    document.getElementById('connection-text').textContent = 'live';
    delay = 1000;
    loadDevices().catch(() => {});
    loadJobs().then(() => { renderUpdateBadges(); onUpdateStates(); }, () => {});
    loadStatus().catch(() => {});
    loadAlerts().catch(() => {});
    api('GET', '/api/setup').then((setup) => { state.setup = setup.current; renderActivity(); }, () => {});
  });
  socket.addEventListener('message', (message) => {
    const event = JSON.parse(message.data);
    if (event.type === 'device') {
      const before = state.devices.get(event.device.device_id);
      if (removing.has(event.device.device_id)) return; // off the list, for now (undo)
      const answered = before && event.device.last_seen && event.device.last_seen !== before.last_seen;
      if (answered) pulseBoard(event.device.device_id);
      onlineLine(before, event.device);
      state.devices.set(event.device.device_id, event.device);
      if (currentRoute() === 'wall') loadWallSoon();
      refreshSimple(event.device.device_id);
      renderDevices();
      if (currentRoute() === `device/${encodeURIComponent(event.device.device_id)}`) {
        renderDeviceStatus(event.device);
        renderDevicePhoto(event.device);
        updateDeviceControls(event.device);
      }
      if (net.selectedNode && net.selectedNode.device_id === event.device.device_id) showNodeDetails(net.selectedNode);
      refreshDevicePanel(event.device.device_id);  // the Devices list's side panel, when it shows this board
      if (answered) pulse(event.device.device_id); // its card, row and page, once drawn again
    } else if (event.type === 'devices') {
      loadDevices().catch(() => {});
    } else if (event.type === 'network') {
      if (!document.getElementById('tab-network').classList.contains('d-none')) loadNetwork().catch(() => {});
    } else if (event.type === 'border-router') {
      borderRouterChanged();
    } else if (event.type === 'alert') {
      onAlert(event.alert);
    } else if (event.type === 'alerts') {
      loadAlerts().catch(() => {});
      if (currentRoute() === 'dashboard') loadDashboard().catch(() => {});
    } else if (event.type === 'setup') {
      onSetup(event.setup);
    } else if (event.type === 'setup-log') {
      onSetupLog(event.line);
    } else if (event.type === 'console') {
      onConsoleLine(event.line);
    } else if (event.type === 'console-state') {
      onConsoleState(event.state);
    } else if (event.type === 'build-log') {
      onBuildLog(event);
    } else if (event.type === 'build') {
      onBuild(event);
      if (event.build.result === 'done' && state.build?.result !== 'done') loadNewBuild(true).catch(() => {});  // a new image: its notice
      state.build = event.build;
      renderActivity();
    } else if (event.type === 'traffic') {
      trafficPulse(event.device_id, event.what, event);
      trafficLine(event.device_id, event.what, event);
    } else if (event.type === 'job') {
      updateTraffic(event.job);
      const finished = ['running', 'paused'].includes(state.jobs.get(event.job.id)?.state) && !['running', 'paused'].includes(event.job.state);
      state.jobs.set(event.job.id, event.job);
      renderJobs();
      renderActivity();
      renderUpdateBadges();  // the boards' rows and cards: updating, restarting...
      onUpdateStates();      // the network map: a board that starts or stops updating, or restarts
      renderNewBuild();      // its button, not while an update runs
      if (finished) {
        loadNewBuild(true).catch(() => {});  // the boards it updated aren't behind any more
        if (!linkMode()) loadHistory().catch(() => {});  // a dashboard link may not read the history
        notify(`Update ${event.job.state}`, event.job.state === 'done' ? 'success' : 'warning');
      }
    }
  });
  socket.addEventListener('close', (event) => {
    // Refused (1008): another device signed out, which the next request turns into the sign-in page
    if (event.code === 1008) api('GET', '/api/status', undefined, { quiet: true }).catch(() => {});
    indicator.className = 'down';
    indicator.title = 'Not connected to the app: is it still running?';
    document.getElementById('connection-text').textContent = 'offline';
    setTimeout(() => connectEvents(Math.min(delay * 2, 15000)), delay);
  });
}

// ------------------------------------------------------------------ status bar

export function renderStatusDevices() {
  const devices = [...state.devices.values()];
  const online = devices.filter((d) => d.online).length;
  document.getElementById('status-devices').textContent =
    devices.length ? `${online}/${devices.length} online` : 'no devices';
}

export function renderActivity() {
  const job = [...state.jobs.values()].find((j) => ['running', 'paused'].includes(j.state));
  const element = document.getElementById('status-activity');
  let text = 'idle';
  if (job && job.state === 'paused') {
    text = 'update paused: check the first device';
  } else if (job) {
    // Two at once while one restarts into the new image: the newest is the one shown
    const running = job.targets.filter((t) => t.status === 'running');
    const target = running[running.length - 1];
    const done = job.targets.filter((t) => !['queued', 'running'].includes(t.status)).length;
    text = `updating ${done + Math.max(running.length, 1)}/${job.targets.length}` + (target ? ` · ${target.label} · ${target.step}` : '') +
      (running.length > 1 ? ` · ${running[0].label} restarting` : '') +
      (target && target.step === 'uploading' ? ` ${Math.round(target.progress * 100)}%` : '') +
      (target && target.waiting_until ? ' · no answer, waiting' : '');
  } else if (state.build && state.build.result === 'running') {
    text = `building ${state.build.profile}`;
  } else if (state.setup && state.setup.state === 'running') {
    text = state.setup.name;
  }
  if (state.console && state.console.open) text += ` · console ${state.console.port || state.console.device_name}`;
  element.textContent = text;
  element.parentElement.classList.toggle('busy', text !== 'idle');  // the whole segment, with its icon
}

export function renderClock() {
  document.getElementById('status-clock').textContent =
    new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

// ------------------------------------------------------------------ status

export async function loadStatus() {
  state.status = await api('GET', '/api/status', undefined, { quiet: true });
  newCode(state.status.code);
  document.getElementById('demo-banner').classList.toggle('d-none', !state.status.demo);
  document.getElementById('sign-out').classList.toggle('d-none', state.status.access !== 'remote');
  // Grafana, served by the app under /grafana/ while it answers on this computer
  document.getElementById('grafana-tab').classList.toggle('d-none', !state.status.grafana);
  document.getElementById('device-grafana').classList.toggle('d-none', !state.status.grafana);
  refreshGrafanaCards();
  // A view-only dashboard link: no watering, beeping, naming or dismissing (the app refuses them too)
  document.documentElement.classList.toggle('link-view', Boolean(state.status.view_only));
  document.title = state.status.demo ? 'Demo · HA-CoAP Fleet Manager' : 'HA-CoAP Fleet Manager';
  return state.status;
}

// ------------------------------------------------------------------ new code after a deploy

// The app restarted with other code for the page (a deploy): this page loads again, at once when
// nothing is being typed or open in a dialog; otherwise a bar says so, with Reload. A page left
// open (in Home Assistant, on a wall tablet) would otherwise run the old code for days. The page's
// own version is in its scripts' address (/v/<version>/js/...), the app's in its status.
const PAGE_VERSION = (import.meta.url.match(/\/v\/([^/]+)\//) || [])[1] || '';

function busyTyping() {
  const el = document.activeElement;
  const typing = el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName));
  return typing || Boolean(document.querySelector('.modal.show'));
}

function newCode(code) {
  if (!code || !PAGE_VERSION || code === PAGE_VERSION) return;
  if (!busyTyping()) { location.reload(); return; }
  if (document.getElementById('app-updated')) return;
  document.body.append(h('div', { id: 'app-updated', class: 'app-updated', role: 'status' },
    'The app was updated.',
    h('button', { class: 'btn btn-sm btn-primary', type: 'button', onclick: () => location.reload() }, 'Reload')));
}
