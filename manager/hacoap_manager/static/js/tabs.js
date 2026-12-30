// The tabs, and which page the address shows.

import { loadAutostart, loadBackups, loadHomeAssistant, loadRemoteAccess, loadSettings, loadStorage, renderSimulatedCount, showSettingsPage } from './settings.js';
import { OLD_FIRMWARE_ROUTES, loadFirmware } from './firmware.js';
import { loadCoapTab } from './coap.js';
import { loadBorderRouter } from './borderrouter.js';
import { loadConsole } from './console.js';
import { loadPush } from './phone.js';
import { loadWeather } from './weather.js';
import { loadDashboard } from './dashboard.js';
import { loadDevicePage } from './device.js';
import { loadGraph } from './graphs.js';
import { loadNetwork, net } from './network.js';
import { loadSummary, loadWall, stopWall, wall } from './pages.js';
import { setNetworkView } from './floorplan.js';
import { LINK_ROUTES, SIMPLE_ROUTES, homeRoute, setMode } from './mode.js';
import { linkMode } from './core.js';
import { loadSimple, renderGeneralSettings, renderSimpleFirmware } from './simple.js';
import { loadNewBuild } from './newbuild.js';
import { loadAssistant, loadAssistantSettings } from './assistant.js';

// ------------------------------------------------------------------ tabs

// The pages with a tab, and their keys (themes.js): 1 to 8 in this order, Settings 0
export const TABS = ['dashboard', 'devices', 'network', 'charts', 'firmware', 'console', 'coap', 'border-router', 'settings'];
export const tabKey = (tab) => (tab === 'settings' ? '0' : String(TABS.indexOf(tab) + 1));
export const keyTab = (key) => (key === '0' ? 'settings' : key === '9' ? null : TABS[Number(key) - 1] || null);
export const PAGES = ['wall', 'summary', 'ask'];  // pages without a number key (Ask: in the sidebar)

// Device pages opened from the wall display get a button back to it, until another tab is shown
let previousTab = null;
let fromWall = false;

// A route is a tab name, or "device/<id>" for one device's page; in the simple view (mode.js),
// "plants", "plant/<id>", "alerts" or "more". A route of one view switches to it; "home" (or
// nothing) is the current view's first page.
export function showTab(route) {
  if (route === 'home' || route === '') route = homeRoute();
  if (linkMode() && !LINK_ROUTES.includes(route.split('/')[0])) route = 'plants';  // a dashboard link: the plants only
  if (!linkMode() && route === 'more') {  // the plants' settings: Settings -> General in the full app
    history.replaceState(null, '', '#settings/general');
    route = 'settings/general';
  }
  if (OLD_FIRMWARE_ROUTES[route.split('/')[0]]) {  // #updates, #images, #builds: parts of the Firmware page now
    route = OLD_FIRMWARE_ROUTES[route.split('/')[0]];
    history.replaceState(null, '', `#${route}`);
  }
  const [name, ...rest] = route.split('/');
  if (SIMPLE_ROUTES.includes(name)) setMode('simple');
  else if (name === 'device' || TABS.includes(name)) setMode('advanced');
  const known = name === 'device' || TABS.includes(name) || PAGES.includes(name) || SIMPLE_ROUTES.includes(name);
  const tab = known ? name : homeRoute();
  if (previousTab === 'wall' && tab !== 'wall') wall.wasFullscreen = Boolean(document.fullscreenElement);
  fromWall = ['device', 'plant'].includes(tab) && (fromWall || previousTab === 'wall');
  document.getElementById('device-to-wall').classList.toggle('d-none', !(fromWall && tab === 'device'));
  previousTab = tab;
  const sideTab = { device: 'devices', plant: 'plants' }[tab] || tab;
  for (const link of document.querySelectorAll('#tabs a[data-tab]')) link.classList.toggle('active', link.dataset.tab === sideTab);
  for (const link of document.querySelectorAll('#simple-nav a')) link.classList.toggle('active', link.dataset.route === bottomTab(tab));
  const current = document.querySelector('#tabs a.active > span');
  document.getElementById('page-title').textContent = current ? current.textContent : tab === 'summary' ? 'Weekly summary' : '';
  closeMenu();
  for (const section of document.querySelectorAll('.tab')) section.classList.toggle('d-none', section.id !== `tab-${tab}`);
  if (SIMPLE_ROUTES.includes(tab)) loadSimple(tab, rest, fromWall).catch(() => {});
  document.body.classList.toggle('wall-mode', tab === 'wall');
  if (tab === 'wall') loadWall().catch(() => {}); else stopWall();
  if (tab === 'summary') loadSummary().catch(() => {});
  if (tab === 'ask') loadAssistant().catch(() => {});
  if (tab === 'dashboard') loadDashboard().catch(() => {});
  if (tab === 'device') loadDevicePage(decodeURIComponent(rest.join('/'))).catch(() => {});
  if (tab === 'charts') loadGraph().catch(() => {});
  if (tab === 'coap') loadCoapTab().catch(() => {});
  if (tab === 'border-router') loadBorderRouter().catch(() => {});
  if (tab === 'console') loadConsole(rest.length ? decodeURIComponent(rest.join('/')) : null).catch(() => {});
  if (tab === 'firmware') loadFirmware(rest[0]);
  if (tab === 'network') {
    loadNetwork().then(() => setNetworkView(['mesh', 'tree', 'floorplan'].includes(rest[0]) ? rest[0] : net.view || 'mesh'), () => {});
  }
  if (name === 'settings') { showSettingsPage(rest[0]); renderGeneralSettings(); renderSimpleFirmware(); loadNewBuild().catch(() => {}); loadSettings(); loadBackups(); loadStorage().catch(() => {}); loadAutostart().catch(() => {}); loadHomeAssistant().catch(() => {}); loadAssistantSettings().catch(() => {}); loadRemoteAccess().catch(() => {}); loadPush().catch(() => {}); loadWeather().catch(() => {}); renderSimulatedCount(); }
}

// The phone's bottom bar: which of its pages a route belongs to (the others are in Menu)
function bottomTab(tab) {
  if (['plants', 'plant'].includes(tab)) return 'plants';
  if (linkMode()) return tab;
  if (['dashboard', 'devices', 'device', 'charts', 'firmware'].includes(tab)) return 'dashboard';
  if (['network', 'border-router'].includes(tab)) return 'network';
  return tab;
}

// Menu (a phone): the sidebar slides in over the page; a page chosen, the backdrop or Esc closes it
const sidebar = document.getElementById('sidebar');
const backdrop = document.getElementById('sidebar-backdrop');
const menuButton = document.getElementById('menu-button');
function closeMenu() {
  sidebar.classList.remove('open');
  backdrop.classList.remove('open');
  menuButton.setAttribute('aria-expanded', 'false');
}
menuButton.addEventListener('click', () => {
  const open = !sidebar.classList.contains('open');
  sidebar.classList.toggle('open', open);
  backdrop.classList.toggle('open', open);
  menuButton.setAttribute('aria-expanded', String(open));
});
backdrop.addEventListener('click', closeMenu);
document.addEventListener('keydown', (event) => { if (event.key === 'Escape') closeMenu(); });
document.getElementById('mobile-search').addEventListener('click', () => document.getElementById('palette-button').click());

for (const link of document.querySelectorAll('#tabs a[data-tab]')) {
  link.addEventListener('click', (event) => { event.preventDefault(); history.replaceState(null, '', `#${link.dataset.tab}`); showTab(link.dataset.tab); });
}
window.addEventListener('hashchange', () => showTab(location.hash.slice(1)));
export const currentRoute = () => location.hash.slice(1) || homeRoute();
