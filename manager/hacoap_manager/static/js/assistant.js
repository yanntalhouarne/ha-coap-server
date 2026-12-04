// The AI assistant: the Ask page (questions about the fleet, answered by an AI service with the
// user's own key, assistant.py on the app's side) and its card in Settings → AI assistant.
// The answers are the model's: drawn from a little markdown by building elements (text only ever as
// text), with links only to the app's own pages (#…) or to https:// addresses.

import { api, busy, h, notify } from './core.js';
import { ask } from './dialog.js';

const STORE = 'hacoap-chat';  // this tab's conversation (sessionStorage): the page reloaded keeps it
const EXAMPLES = [
  'Which plants need water soon?',
  'Is anything wrong with the boards?',
  'How did the soil moisture change this week?',
  'Which board has the weakest link?',
  'Are all the boards on the newest firmware?',
  'What happened while I was away?',
];

const chat = { id: null, items: [], running: null, info: null };

const log = document.getElementById('chat-log');
const input = document.getElementById('chat-input');
const sendButton = document.getElementById('chat-send');
const stopButton = document.getElementById('chat-stop');

// ------------------------------------------------------------------ markdown, as elements

const SAFE_LINK = /^(#[\w/%.-]*|https:\/\/[^\s]+)$/;

function link(text, href) {
  if (!SAFE_LINK.test(href)) return h('span', {}, text);
  return href.startsWith('#') ? h('a', { href }, text) : h('a', { href, target: '_blank', rel: 'noopener noreferrer' }, text);
}

// **bold**, *italic*, `code` and [links](…) in a line
function inline(text) {
  const out = [];
  const pattern = /`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)|(?<![\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])/g;
  let last = 0;
  for (const m of text.matchAll(pattern)) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] !== undefined) out.push(h('code', {}, m[1]));
    else if (m[2] !== undefined) out.push(h('strong', {}, inline(m[2])));
    else if (m[3] !== undefined) out.push(link(m[3], m[4]));
    else out.push(h('em', {}, m[5]));
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const cells = (line) => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());

export function markdown(text) {
  const lines = text.replace(/\r/g, '').split('\n');
  const blocks = [];
  let paragraph = [];
  let list = null;
  const endParagraph = () => {
    if (paragraph.length) blocks.push(h('p', {}, paragraph.flatMap((line, i) => (i ? [h('br'), ...inline(line)] : inline(line)))));
    paragraph = [];
  };
  const end = () => { endParagraph(); list = null; };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    let m;
    if (line.trim().startsWith('```')) {  // a code block, to its closing fence (or the end, while it's written)
      end();
      const code = [];
      while (++i < lines.length && !lines[i].trim().startsWith('```')) code.push(lines[i]);
      blocks.push(h('pre', { class: 'chat-code' }, h('code', {}, code.join('\n'))));
    } else if (!line.trim()) {
      end();
    } else if ((m = line.match(/^(#{1,6})\s+(.*)$/))) {
      end();
      blocks.push(h('div', { class: `chat-h chat-h${Math.min(m[1].length, 3)}`, role: 'heading', 'aria-level': String(Math.min(m[1].length + 2, 6)) }, inline(m[2])));
    } else if (line.trim().startsWith('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      end();
      const head = cells(line);
      const rows = [];
      for (i += 2; i < lines.length && lines[i].trim().startsWith('|'); i++) rows.push(cells(lines[i]));
      i--;
      blocks.push(h('div', { class: 'table-responsive' }, h('table', { class: 'table table-sm chat-table' },
        h('thead', {}, h('tr', {}, head.map((c) => h('th', {}, inline(c))))),
        h('tbody', {}, rows.map((row) => h('tr', {}, head.map((_, n) => h('td', {}, inline(row[n] || '')))))))));
    } else if ((m = line.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$/))) {
      endParagraph();
      const kind = m[1] ? 'ol' : 'ul';
      if (!list || list.tagName.toLowerCase() !== kind) {
        list = h(kind, { class: 'chat-list' });
        if (m[1] && m[1] !== '1') list.setAttribute('start', m[1]);
        blocks.push(list);
      }
      list.append(h('li', {}, inline(m[2])));
    } else if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) {
      end();
      blocks.push(h('hr'));
    } else {
      if (list && /^\s{2,}/.test(line)) { list.lastChild.append(' ', ...inline(line.trim())); continue; }  // a list item's next line
      list = null;
      paragraph.push(line);
    }
  }
  end();
  return blocks;
}

// ------------------------------------------------------------------ the conversation

function save() {
  try { sessionStorage.setItem(STORE, JSON.stringify({ id: chat.id, items: chat.items })); } catch { /* full: not kept */ }
}

function restore() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(STORE) || 'null');
    if (saved && Array.isArray(saved.items)) Object.assign(chat, { id: saved.id || null, items: saved.items });
  } catch { /* none */ }
}

const tokens = (n) => (n >= 10000 ? `${Math.round(n / 1000)}k` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

function renderAnswer(item) {
  const parts = item.parts.map((part) => (part.kind === 'tools'
    ? h('div', { class: 'chat-tools' }, part.labels.map((label) => h('span', { class: 'chat-tool' }, label)))
    : h('div', { class: 'chat-text' }, markdown(part.text))));
  const waiting = item === chat.running?.item && !item.parts.length;
  return h('div', { class: 'chat-msg chat-answer' },
    waiting ? h('div', { class: 'chat-thinking text-body-secondary' }, 'Looking…') : null,
    parts,
    item.notices?.map((text) => h('div', { class: 'chat-notice text-body-secondary' }, text)),
    item.error ? h('div', { class: 'chat-error text-danger' }, item.error) : null,
    item.usage ? h('div', { class: 'chat-usage text-body-secondary', title: 'Tokens this answer used: read (what the app sent) and written' },
      `${tokens(item.usage.input_tokens)} tokens read · ${tokens(item.usage.output_tokens)} written`) : null);
}

function render() {
  const examples = document.getElementById('chat-examples');
  examples.classList.toggle('d-none', chat.items.length > 0 || !chat.info?.ready);
  log.replaceChildren(...chat.items.map((item) => (item.role === 'user'
    ? h('div', { class: 'chat-msg chat-question' }, item.text)
    : renderAnswer(item))));
  document.getElementById('chat-new').disabled = !chat.items.length || Boolean(chat.running);
}

let drawing = false;
function renderSoon() {  // the answer as it's written: once a frame
  if (drawing) return;
  drawing = true;
  requestAnimationFrame(() => {
    drawing = false;
    const near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    render();
    if (near) log.scrollTop = log.scrollHeight;
  });
}

function setRunning(running) {
  chat.running = running;
  sendButton.classList.toggle('d-none', Boolean(running));
  stopButton.classList.toggle('d-none', !running);
  input.disabled = Boolean(running);
}

function handle(item, event) {
  if (event.type === 'chat') {
    if (chat.id && event.id !== chat.id) item.notices.push('(A new conversation: the app had forgotten the earlier one, so this answer doesn\'t know about it.)');
    chat.id = event.id;
  } else if (event.type === 'text') {
    const last = item.parts.at(-1);
    if (last && last.kind === 'text') last.text += event.text; else item.parts.push({ kind: 'text', text: event.text });
  } else if (event.type === 'tool') {
    const last = item.parts.at(-1);
    if (last && last.kind === 'tools') last.labels.push(event.label); else item.parts.push({ kind: 'tools', labels: [event.label] });
  } else if (event.type === 'notice') {
    item.notices.push(event.text);
  } else if (event.type === 'error') {
    item.error = event.text;
  } else if (event.type === 'done') {
    item.usage = { input_tokens: event.input_tokens, output_tokens: event.output_tokens };
  }
  renderSoon();
}

async function send(question) {
  question = question.trim();
  if (!question || chat.running) return;
  const item = { role: 'assistant', parts: [], notices: [], error: null, usage: null };
  chat.items.push({ role: 'user', text: question }, item);
  const controller = new AbortController();
  setRunning({ item, controller });
  input.value = '';
  render();
  log.scrollTop = log.scrollHeight;
  try {
    const response = await fetch('/api/assistant/chat', {
      method: 'POST', signal: controller.signal,
      headers: { 'X-HACoap': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_id: chat.id, message: question, utc_offset_min: new Date().getTimezoneOffset() }),
    });
    if (response.status === 401) { window.location.href = '/login'; return; }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : response.statusText);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let end;
      while ((end = buffer.indexOf('\n\n')) >= 0) {
        const chunk = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        for (const line of chunk.split('\n')) {
          if (line.startsWith('data: ')) handle(item, JSON.parse(line.slice(6)));
        }
      }
    }
    if (!item.usage && !item.error) item.error = 'The answer stopped before its end (the connection to the app?). Ask again.';
  } catch (error) {
    if (error.name === 'AbortError') item.notices.push('Stopped. This question isn\'t part of the conversation: the next one starts from the answer before.');
    else item.error = error.message === 'Failed to fetch' ? 'The app didn\'t answer (is it running?)' : error.message;
  } finally {
    setRunning(null);
    save();
    render();
    if (!matchMedia('(pointer: coarse)').matches) input.focus();
    if (document.querySelector('#section-ai:not(.d-none)')) loadAssistantSettings().catch(() => {});
  }
}

async function newChat() {
  if (chat.running) return;
  if (chat.id) api('DELETE', `/api/assistant/chat/${encodeURIComponent(chat.id)}`, undefined, { quiet: true }).catch(() => {});
  Object.assign(chat, { id: null, items: [] });
  save();
  render();
  input.focus();
}

// The page shown (tabs.js): set up, or how to
export async function loadAssistant() {
  restore();
  const info = await api('GET', '/api/assistant', undefined, { quiet: true }).catch((error) => ({ ready: false, error: error.message }));
  chat.info = info;
  const service = (info.services || []).find((s) => s.id === info.service);
  document.getElementById('chat-setup').classList.toggle('d-none', Boolean(info.ready));
  document.getElementById('chat-form').classList.toggle('d-none', !info.ready);
  document.getElementById('chat-service').textContent = info.ready && service
    ? `${service.label.replace(/ \(.*\)$/, '')} · ${info.model}` : '';
  document.getElementById('chat-privacy').textContent = !service ? ''
    : service.id === 'ollama' ? 'Your questions and what the app looks up go to Ollama, on the computer at its address.'
      : `Your questions and what the app looks up (readings, names, notes) go to ${service.who}, billed to your key.`;
  render();
  log.scrollTop = log.scrollHeight;
  if (info.ready && !matchMedia('(pointer: coarse)').matches) input.focus();
}

document.getElementById('chat-form').addEventListener('submit', (event) => { event.preventDefault(); send(input.value); });
input.addEventListener('keydown', (event) => {  // Enter sends, Shift+Enter is a new line
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(input.value); }
});
stopButton.addEventListener('click', () => chat.running?.controller.abort());
document.getElementById('chat-new').addEventListener('click', newChat);
document.getElementById('chat-examples').replaceChildren(...EXAMPLES.map((text) =>
  h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary chat-example', onclick: () => send(text) }, text)));

// ------------------------------------------------------------------ Settings → AI assistant

const settings = { info: null };
const field = (id) => document.getElementById(id);

function showService() {
  const service = (settings.info?.services || []).find((s) => s.id === field('ai-service').value);
  const own = service && ['ollama', 'custom'].includes(service.id);
  field('ai-url-col').classList.toggle('d-none', !own);
  field('ai-key-col').classList.toggle('d-none', !service);
  field('ai-model-col').classList.toggle('d-none', !service);
  field('ai-buttons').classList.toggle('d-none', !service);
  if (!service) return;
  const current = service.id === settings.info.service;
  if (own && !field('ai-url').value) field('ai-url').value = current ? settings.info.base_url : service.base_url;
  field('ai-url').placeholder = service.base_url || 'https://…/v1';
  field('ai-key').value = '';
  field('ai-key').placeholder = service.key_set ? 'saved (paste a new one to replace it)' : service.key_needed ? 'paste it here' : 'none needed (or paste one)';
  field('ai-key-hint').textContent = `Where: ${service.key_hint}.`;
  field('ai-forget').classList.toggle('d-none', !service.key_set);
  if (!current) field('ai-model').value = service.id === 'claude' ? 'claude-opus-5-5' : '';
  field('ai-state').textContent = '';
}

function renderUsage(rows) {
  if (!rows.length) { field('ai-usage').replaceChildren(h('span', { class: 'text-body-secondary' }, 'No questions this month yet.')); return; }
  field('ai-usage').replaceChildren(h('div', { class: 'mb-1' }, 'This month:'), h('table', { class: 'table table-sm w-auto mb-0' },
    h('thead', {}, h('tr', {}, h('th', {}, 'Service and model'), h('th', { class: 'text-end' }, 'Questions'),
      h('th', { class: 'text-end' }, 'Tokens read'), h('th', { class: 'text-end' }, 'Tokens written'))),
    h('tbody', {}, rows.map((r) => h('tr', {}, h('td', {}, `${r.service} · ${r.model}`), h('td', { class: 'text-end' }, r.questions),
      h('td', { class: 'text-end' }, r.input_tokens.toLocaleString()), h('td', { class: 'text-end' }, r.output_tokens.toLocaleString()))))));
}

export async function loadAssistantSettings() {
  const info = await api('GET', '/api/assistant', undefined, { quiet: true });
  settings.info = info;
  field('ai-service').replaceChildren(h('option', { value: '' }, 'Off (no assistant)'),
    ...info.services.map((s) => h('option', { value: s.id }, s.label)));
  field('ai-service').value = info.service;
  field('ai-model').value = info.model;
  field('ai-url').value = ['ollama', 'custom'].includes(info.service) ? info.base_url : '';
  showService();
  field('ai-state').textContent = info.ready ? 'Ready: ask on the Ask page.' : info.service ? 'Not ready yet: a key and a model.' : '';
  renderUsage(info.usage || []);
}

function typed() {
  const service = field('ai-service').value;
  return { service, base_url: ['ollama', 'custom'].includes(service) ? field('ai-url').value.trim() : '', key: field('ai-key').value.trim() || null };
}

field('ai-service').addEventListener('change', () => { field('ai-url').value = ''; showService(); });
field('ai-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  await api('PUT', '/api/assistant', { ...typed(), model: field('ai-model').value.trim() })
    .then(() => { notify('Saved', 'success', 2000); loadAssistantSettings().catch(() => {}); }, () => {});
});
field('ai-check').addEventListener('click', (event) => busy(event.target, async () => {
  field('ai-state').textContent = '';
  const { models } = await api('POST', '/api/assistant/models', typed());
  field('ai-models').replaceChildren(...models.map((m) => h('option', { value: m.id }, m.name !== m.id ? m.name : null)));
  field('ai-state').replaceChildren(h('span', { class: 'text-success' }, `It works: ${models.length} model(s). `),
    models.length ? 'Pick one in Model (click it, or start typing), then Save.' : '');
  if (!field('ai-model').value && models.length) field('ai-model').focus();
}));
field('ai-forget').addEventListener('click', async () => {
  const service = field('ai-service').value;
  const label = field('ai-service').selectedOptions[0]?.textContent || service;
  if (!await ask(`Remove the saved key for ${label}? The app forgets it; the key still works at the service until you delete it there.`,
    { ok: 'Remove', danger: true })) return;
  await api('PUT', '/api/assistant', { ...typed(), model: field('ai-model').value.trim(), key: '' }).then(() => { notify('Key removed', 'success', 2000); loadAssistantSettings().catch(() => {}); }, () => {});
});
