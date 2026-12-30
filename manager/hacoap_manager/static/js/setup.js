// Setting the plants up at once (their name, room, watering target and tank, every board on one
// form), and calibrating a board's soil sensor step by step (dry soil, then water, then saved on
// the board).

import { api, busy, h, notify, state } from './core.js';
import { deviceName } from './devices.js';
import { countTo, waitForBoard } from './motion.js';

// ------------------------------------------------------------------ the plants, all at once

const SETUP_FIELDS = [
  { name: 'plant', label: 'Plant name', type: 'text', placeholder: 'spider plant', help: 'What it\'s called first, everywhere' },
  { name: 'name', label: 'Node name', type: 'text', placeholder: 'ha-coap-7', help: 'The board\'s name, shown next to the plant\'s' },
  { name: 'location', label: 'Room', type: 'text', placeholder: 'kitchen', list: 'setup-rooms' },
  { name: 'water_below', label: 'Water under (%)', type: 'number', min: 0, max: 100, help: 'Empty: the default target' },
  { name: 'tank_ml', label: 'Tank (ml)', type: 'number', min: 10, help: 'Empty: no tank' },
];

const valueOf = (device, name) => (device[name] === null || device[name] === undefined ? '' : String(device[name]));

export function openPlantSetup() {
  const devices = [...state.devices.values()].sort((a, b) => (a.name || a.device_id).localeCompare(b.name || b.device_id));
  const rooms = [...new Set(devices.map((d) => (d.location || '').trim()).filter(Boolean))].sort();
  const inputs = new Map();  // device_id: {field: input}
  const rows = devices.map((device) => {
    const fields = {};
    inputs.set(device.device_id, fields);
    return h('tr', {},
      h('td', { class: 'text-nowrap' }, h('span', { class: `online-dot ${device.online ? 'on' : 'off'}` }),
        h('span', { class: 'small font-monospace' }, device.device_id)),
      SETUP_FIELDS.map((f) => {
        fields[f.name] = h('input', { class: 'form-control form-control-sm', type: f.type, value: valueOf(device, f.name),
          placeholder: f.name === 'water_below' && device.water_target ? String(device.water_target) : f.placeholder || '',
          min: f.min, max: f.max, list: f.list, 'aria-label': `${f.label}, ${device.name || device.device_id}` });
        return h('td', {}, fields[f.name]);
      }));
  });
  const body = document.getElementById('setup-body');
  body.replaceChildren(
    h('p', { class: 'small text-body-secondary' }, 'Every board on one form: its plant\'s name, its node name, the room it\'s in, the soil ',
      'moisture under which it needs water, and its water tank\'s size. Only what you change is saved.'),
    devices.length ? h('div', { class: 'table-responsive' }, h('table', { class: 'table table-sm align-middle setup-table mb-0' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Board'), SETUP_FIELDS.map((f) => h('th', { title: f.help || '' }, f.label)))),
      h('tbody', {}, rows)))
      : h('p', { class: 'text-body-secondary' }, 'No boards yet: find them on the Devices tab first.'),
    h('datalist', { id: 'setup-rooms' }, rooms.map((r) => h('option', { value: r }))));
  const save = document.getElementById('setup-save');
  save.onclick = () => busy(save, async () => {
    let saved = 0;
    const failed = [];
    for (const device of devices) {
      const changes = {};
      for (const [name, input] of Object.entries(inputs.get(device.device_id))) {
        if (input.value.trim() !== valueOf(device, name)) changes[name] = input.value.trim();
      }
      if (!Object.keys(changes).length) continue;
      try {
        await api('PATCH', `/api/devices/${encodeURIComponent(device.device_id)}`, changes, { quiet: true });
        saved++;
      } catch (err) {
        failed.push(`${device.name || device.device_id}: ${err.message}`);
      }
    }
    if (failed.length) return notify(`Not saved: ${failed.join('; ')}`, 'danger', 9000);
    notify(saved ? `Saved ${saved} plant${saved === 1 ? '' : 's'}` : 'Nothing changed', saved ? 'success' : 'info', 2500);
    bootstrap.Modal.getOrCreateInstance(document.getElementById('setup-modal')).hide();
  });
  bootstrap.Modal.getOrCreateInstance(document.getElementById('setup-modal')).show();
}

document.getElementById('setup-open').addEventListener('click', openPlantSetup);

// ------------------------------------------------------------------ calibrating the soil sensor

const STEPS = [
  { key: 'dry', title: 'In dry soil', text: 'Push the sensor into dry soil (or hold it in the air), up to its line, and wait a few seconds. Then measure: do it twice or three times, until the value settles.' },
  { key: 'wet', title: 'In water', text: 'Now put it in a glass of water, up to its line (not the electronics above it). Measure again until it settles.' },
  { key: 'save', title: 'Save on the board', text: '' },
];
const MIN_SPAN_MV = 100;  // dry this much above wet at least, or the readings are mostly noise

export function openCalibration(device) {
  const how = { transport: 'udp', serial_port: device.serial_port };
  const path = `/api/devices/${encodeURIComponent(device.device_id)}/board-settings`;
  const values = { dry: null, wet: null };
  let step = 0;
  const body = document.getElementById('calibrate-body');
  document.getElementById('calibrate-title').textContent = `Calibrate ${deviceName(device)}'s soil sensor`;

  const render = () => {
    const current = STEPS[step];
    const progress = h('ol', { class: 'calibrate-steps' }, STEPS.map((s, i) =>
      h('li', { class: i < step ? 'done' : i === step ? 'current' : '' }, s.title,
        s.key !== 'save' && values[s.key] !== null ? h('span', { class: 'text-body-secondary' }, ` · ${values[s.key]} mV`) : '')));
    if (current.key === 'save') {
      const span = values.dry - values.wet;
      const ok = span >= MIN_SPAN_MV;
      const save = h('button', { class: 'btn btn-primary', type: 'button', disabled: !ok }, 'Save on the board');
      save.onclick = () => waitForBoard(save, async () => {
        await api('PUT', path, { values: { soil_dry_mv: values.dry, soil_wet_mv: values.wet }, ...how });
        notify('Saved: its readings use it from its next sample', 'success', 4000);
        bootstrap.Modal.getOrCreateInstance(document.getElementById('calibrate-modal')).hide();
      }, device.device_id);
      body.replaceChildren(progress,
        h('p', {}, `Dry: ${values.dry} mV, wet: ${values.wet} mV, so 0 % at ${values.dry} mV and 100 % at ${values.wet} mV.`),
        ok ? null : h('div', { class: 'alert alert-warning py-2 small' }, span <= 0
          ? 'The water reading isn\'t below the dry one: were the steps swapped, or is the sensor unplugged? Measure again.'
          : `They're only ${span} mV apart: the readings would be mostly noise. Is the sensor plugged in, and in the soil, then the water?`),
        h('div', { class: 'd-flex gap-2' }, h('button', { class: 'btn btn-outline-secondary', type: 'button', onclick: () => { step = 0; render(); } }, 'Start again'), save));
      return;
    }
    const reading = h('div', { class: 'calibrate-reading' }, values[current.key] === null ? '–' : `${values[current.key]} mV`);
    const measure = h('button', { class: 'btn btn-outline-primary', type: 'button' }, 'Measure');
    const next = h('button', { class: 'btn btn-primary', type: 'button', disabled: values[current.key] === null }, 'Next');
    measure.onclick = () => waitForBoard(measure, async () => {
      const fresh = await api('POST', `${path}/sample`, how);
      if (fresh.soil_mv === null || fresh.soil_mv === undefined) {
        notify('The board couldn\'t read its soil sensor: is it plugged in?', 'warning', 6000);
        return;
      }
      values[current.key] = fresh.soil_mv;
      countTo(reading, `calibrate-step:${device.device_id}`, fresh.soil_mv, (v) => `${v} mV`);
      next.disabled = false;
    }, device.device_id);
    next.onclick = () => { step++; render(); };
    body.replaceChildren(progress, h('p', {}, current.text), reading,
      h('div', { class: 'd-flex gap-2' }, step ? h('button', { class: 'btn btn-outline-secondary', type: 'button', onclick: () => { step--; render(); } }, 'Back') : null,
        measure, next),
      h('p', { class: 'small text-body-secondary mt-3 mb-0' }, 'Each measure wakes the board\'s sensor at once; the board polls fast for 30 s, like an update.'));
  };
  render();
  bootstrap.Modal.getOrCreateInstance(document.getElementById('calibrate-modal')).show();
}
