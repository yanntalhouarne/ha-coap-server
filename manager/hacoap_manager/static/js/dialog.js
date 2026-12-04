// In-app dialogs in place of the browser's confirm() and prompt(): in the app's colours, with a
// button that says what it does. A native <dialog>, so it shows above everything (a modal, the side
// panel), keeps the keyboard in itself, and Esc or a click outside it is "no".
//   ask(message, { ok, danger })          -> true or false
//   askText(message, value, { ok, list }) -> the text typed, or null
//   showText(message, text)               -> a box to copy from, where the clipboard can't be used

import { h } from './core.js';

let showing = null;  // the dialog open: another one answers it "no"

function open({ message, title = null, ok = 'OK', cancel = 'Cancel', danger = false, field = null, focus = null }) {
  if (showing) showing.close();
  return new Promise((resolve) => {
    let answer = false;
    const box = h('dialog', { class: 'ask-dialog', 'aria-label': title || ok });
    const okButton = h('button', { class: `btn btn-sm ${danger ? 'btn-danger' : 'btn-primary'}`, type: 'submit' }, ok);
    const cancelButton = cancel
      ? h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button', onclick: () => box.close() }, cancel) : null;
    const form = h('form', { class: 'ask-form', method: 'dialog' },
      title ? h('h5', { class: 'ask-title' }, title) : null,
      message ? h('div', { class: 'ask-message' }, message) : null,
      field,
      h('div', { class: 'ask-buttons' }, cancelButton, okButton));
    form.addEventListener('submit', (event) => { event.preventDefault(); answer = true; box.close(); });
    box.append(form);
    box.addEventListener('click', (event) => { if (event.target === box) box.close(); });  // outside the form: the backdrop
    box.addEventListener('close', () => {
      box.remove();
      if (showing === box) showing = null;
      resolve(answer);
    });
    // In an open Bootstrap modal or side panel, which pulls the keyboard back into itself otherwise
    (document.querySelector('.modal.show, .offcanvas.show') || document.body).append(box);
    showing = box;
    box.showModal();
    // A question that removes or replaces something starts on Cancel, as Enter shouldn't do it
    (focus || (danger && cancelButton) || okButton).focus();
  });
}

export function ask(message, options = {}) {
  return open({ message, ...options });
}

export async function askText(message, value = '', { list = [], placeholder = null, ...options } = {}) {
  const listId = list.length ? `ask-list-${Date.now()}` : null;
  const input = h('input', { class: 'form-control', type: 'text', value: value ?? '', placeholder, list: listId,
    autocomplete: 'off', 'aria-label': message });
  const field = h('div', { class: 'ask-field' }, input,
    listId ? h('datalist', { id: listId }, list.map((item) => h('option', { value: item }))) : null);
  setTimeout(() => input.select(), 0);
  const yes = await open({ message, ok: 'Save', ...options, field, focus: input });
  return yes ? input.value : null;
}

export async function showText(message, text) {
  const area = h('textarea', { class: 'form-control mono small', rows: Math.min(6, Math.ceil(text.length / 60) + 1), readonly: true }, text);
  setTimeout(() => area.select(), 0);
  await open({ message, ok: 'Done', cancel: null, field: h('div', { class: 'ask-field' }, area), focus: area });
}
