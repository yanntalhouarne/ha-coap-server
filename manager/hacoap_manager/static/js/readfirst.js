// Read first, edit on demand: a card's values as text with Edit; Edit shows its form in place, with
// Save and Cancel. A form being edited isn't drawn again by live updates (editing()).

import { h, svg } from './core.js';

export function readFirst(summary, form, { label = 'Edit' } = {}) {
  const editButton = h('button', { class: 'btn btn-sm btn-outline-secondary read-edit link-action', type: 'button' },
    svg('svg', { class: 'icon', 'aria-hidden': 'true' }, svg('use', { href: '#i-pencil' })), ` ${label}`);
  const view = h('div', { class: 'read-view' }, h('div', { class: 'read-summary' }, summary), editButton);
  const box = h('div', { class: 'read-first' }, view, form);
  const cancel = h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button' }, 'Cancel');
  const submit = form.querySelector('[type="submit"]');
  if (submit) submit.after(cancel);
  const show = (editing) => {
    box.classList.toggle('editing', editing);
    view.classList.toggle('d-none', editing);
    form.classList.toggle('d-none', !editing);
  };
  editButton.addEventListener('click', () => {
    show(true);
    const first = form.querySelector('input:not([type="hidden"]), select, textarea');
    if (first) first.focus();
  });
  cancel.addEventListener('click', () => { form.reset(); show(false); });
  // Saved: the card is drawn again with the new values (its own handler); until then, back to the text
  form.addEventListener('submit', () => setTimeout(() => {
    if (document.activeElement && box.contains(document.activeElement)) document.activeElement.blur();
  }, 0));
  show(false);
  return box;
}

// Whether a form in this element is being edited (live updates leave it alone meanwhile)
export const editing = (element) => Boolean(element && element.querySelector('.read-first.editing'));

// A definition list of label -> value, the read-only side of a card
export function facts(rows) {
  return h('dl', { class: 'read-facts' }, ...rows.filter(Boolean).flatMap(([label, value]) =>
    [h('dt', {}, label), h('dd', {}, value === '' || value === null || value === undefined ? h('span', { class: 'text-body-secondary' }, '–') : value)]));
}
