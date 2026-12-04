// The plants pages or the rest. Every page is in the same frame (the sidebar on a computer, the
// bars and the Menu drawer on a phone, js/tabs.js); the plants pages (their list, a plant, the
// alerts, their settings) keep a narrower, centred layout (.simple-mode), which theme.js marks from
// the address before the page is drawn.

// A dashboard link only opens the plants, the alerts, their settings, the wall display, and the
// network map and charts to look at
const LINK = new URLSearchParams(location.search).has('key');
export const LINK_ROUTES = ['plants', 'plant', 'alerts', 'more', 'wall', 'network', 'charts'];

// The plants pages
export const SIMPLE_ROUTES = ['plants', 'plant', 'alerts', 'more'];

let mode = document.documentElement.classList.contains('simple-mode') ? 'simple' : 'advanced';

// Whether a plants page is shown (the wall display's cards open a plant's page from there)
export const simpleMode = () => mode === 'simple';

export function setMode(next) {
  mode = next === 'advanced' ? 'advanced' : 'simple';
  document.documentElement.classList.toggle('simple-mode', mode === 'simple');
}

// Where an empty address (or "#home") goes: the plants, what most visits are for
export const homeRoute = () => 'plants';
export const linkPage = () => LINK;
