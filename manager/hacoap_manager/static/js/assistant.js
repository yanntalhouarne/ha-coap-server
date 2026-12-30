// The AI assistant: the Ask page (questions about the fleet, answered by an AI service with the
// user's own key, assistant.py on the app's side) and its card in Settings → AI assistant; and the
// keys for Claude Desktop and Claude Code (the app's MCP server, mcpserver.py), in the card under it.
// The answers are the model's: drawn from a little markdown by building elements (text only ever as
// text), with links only to the app's own pages (#…) or to https:// addresses.

import { api, busy, h, notify, state, svg, when } from './core.js';
import { ask, showText } from './dialog.js';
import { SETUP_NAME, unixSetup, windowsSetup } from './mcpsetup.js';

const STORE = 'hacoap-chat';  // this tab's conversation (sessionStorage): the page reloaded keeps it
const EXAMPLES = [
  'Which plants need water soon?',
  'Is anything wrong with the boards?',
  'How did the soil moisture change this week?',
  'Which board has the weakest link?',
  'Are all the boards on the newest firmware?',
  'What happened while I was away?',
  'Are my watering targets right for each plant?',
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
    for (const part of chat.items.flatMap((item) => item.parts || [])) if (part.state === 'working') part.state = 'pending';
  } catch { /* none */ }
}

// ------------------------------------------------------------------ speaking and listening (the browser's own)

const icon = (...paths) => svg('svg', { viewBox: '0 0 24 24', width: '18', height: '18', fill: 'none', stroke: 'currentColor',
  'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' },
...paths.map((d) => svg('path', { d })));
const MIC = ['M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z', 'M19 11a7 7 0 0 1-14 0', 'M12 18v3'];
const SPEAKER = ['M11 5 6 9H3v6h3l5 4z', 'M15.5 8.5a5 5 0 0 1 0 7', 'M18.5 5.5a9 9 0 0 1 0 13'];

// An answer as plain words, to be read aloud: its text, without the markdown's marks
function spoken(item) {
  return item.parts.filter((part) => part.kind === 'text').map((part) => part.text).join('\n')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')   // [basil](#device/…): basil
    .replace(/^\s*\|?[-: |]+\|?\s*$/gm, '')       // a table's rule
    .replace(/[*_`#>|]/g, ' ')
    .replace(/^\s*[-+]\s+/gm, '')
    .replace(/[ \t]+/g, ' ')
    .trim();
}

const reader = { item: null };
function readAloud(item) {
  const speaking = reader.item === item;
  speechSynthesis.cancel();
  reader.item = null;
  if (!speaking) {
    const utterance = new SpeechSynthesisUtterance(spoken(item));
    utterance.onend = utterance.onerror = () => { if (reader.item === item) { reader.item = null; render(); } };
    reader.item = item;
    speechSynthesis.speak(utterance);
  }
  render();
}

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const mic = document.getElementById('chat-mic');
const listening = { recognition: null, before: '' };

function setListening(recognition) {
  listening.recognition = recognition;
  mic.classList.toggle('chat-mic-on', Boolean(recognition));
  mic.setAttribute('aria-pressed', String(Boolean(recognition)));
  mic.title = recognition ? 'Listening… (click to stop)' : 'Speak your question (click again to stop)';
}

// Speak a question: the words go in the box as they're heard, to check before sending
function listen() {
  if (listening.recognition) { listening.recognition.stop(); return; }
  if (chat.running) return;
  const recognition = new Recognition();
  recognition.lang = navigator.language || 'en-US';
  recognition.interimResults = true;
  recognition.continuous = false;
  listening.before = input.value.trim() ? `${input.value.trim()} ` : '';
  recognition.onresult = (event) => {
    const heard = Array.from(event.results, (result) => result[0].transcript).join('');
    input.value = listening.before + heard;
  };
  recognition.onerror = (event) => {
    if (event.error === 'no-speech' || event.error === 'aborted') return;
    notify(event.error === 'not-allowed' || event.error === 'service-not-allowed'
      ? (window.isSecureContext ? 'The browser didn\'t allow the microphone: allow it for this page in its settings.'
        : 'The browser only allows the microphone on a secure address: open the app at its https:// address (the phone app\'s).')
      : event.error === 'network' ? 'The browser couldn\'t reach its speech service (it needs the internet).'
        : `The microphone didn't work (${event.error}).`, 'warning');
  };
  recognition.onend = () => {
    setListening(null);
    input.focus();
  };
  setListening(recognition);
  try { recognition.start(); } catch { setListening(null); }
}

const tokens = (n) => (n >= 10000 ? `${Math.round(n / 1000)}k` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

// A change the assistant proposed (watering, a watering target...): nothing happens until Do it
async function decide(part, yes) {
  part.state = 'working';
  render();
  try {
    const result = await api('POST', `/api/assistant/actions/${encodeURIComponent(part.id)}`, { do: yes }, { quiet: true });
    Object.assign(part, { state: result.state, result: result.text });
  } catch (error) {
    Object.assign(part, { state: 'failed', result: error.message });
  }
  save();
  render();
}

function renderAction(part) {
  const pending = part.state === 'pending' || part.state === 'working';
  return h('div', { class: `chat-action chat-action-${part.state}`, role: 'group', 'aria-label': part.title || 'A change to confirm' },
    h('div', { class: 'chat-action-text' }, part.summary),
    pending
      ? h('div', { class: 'chat-action-buttons' },
        h('button', { type: 'button', class: 'btn btn-sm btn-primary', disabled: part.state === 'working', onclick: () => decide(part, true) },
          part.state === 'working' ? 'Doing it…' : 'Do it'),
        h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary', disabled: part.state === 'working', onclick: () => decide(part, false) }, 'Cancel'))
      : h('div', { class: `chat-action-result ${part.state === 'done' ? 'text-success' : part.state === 'failed' ? 'text-danger' : 'text-body-secondary'}`, role: 'status' },
        part.result || ''));
}

function renderAnswer(item) {
  const parts = item.parts.map((part) => (part.kind === 'tools'
    ? h('div', { class: 'chat-tools' }, part.labels.map((label) => h('span', { class: 'chat-tool' }, label)))
    : part.kind === 'action' ? renderAction(part)
      : h('div', { class: 'chat-text' }, markdown(part.text))));
  return h('div', { class: 'chat-msg chat-answer' },
    parts,
    item === chat.running?.item ? thinking(item) : null,
    item.notices?.map((text) => h('div', { class: 'chat-notice text-body-secondary' }, text)),
    item.error ? h('div', { class: 'chat-error text-danger' }, item.error) : null,
    item.usage ? h('div', { class: 'chat-usage text-body-secondary' },
      'speechSynthesis' in window && item.parts.some((part) => part.kind === 'text')
        ? h('button', { type: 'button', class: `btn btn-link btn-sm chat-speak${reader.item === item ? ' chat-speaking' : ''}`,
          'aria-pressed': String(reader.item === item), title: reader.item === item ? 'Stop reading' : 'Read it aloud',
          'aria-label': reader.item === item ? 'Stop reading' : 'Read it aloud', onclick: () => readAloud(item) }, icon(...SPEAKER)) : null,
      h('span', { title: 'Tokens this answer used: read (what the app sent) and written' },
        `${tokens(item.usage.input_tokens)} tokens read · ${tokens(item.usage.output_tokens)} written`)) : null);
}

// While the answer runs and nothing is being written (before it starts, after each look-up, when
// the model pauses): what it's doing, and for how long once it's been a while
const QUIET_MS = 1200;   // no text for this long: it's thinking (or searching) again
function thinking(item) {
  const now = Date.now();
  if (now - (item.lastText || 0) < QUIET_MS) return null;
  const seconds = Math.round((now - Math.max(item.lastText || 0, item.lastEvent || item.started)) / 1000);
  return h('div', { class: 'chat-thinking text-body-secondary' },  // (not a live region: redrawn every half second)
    h('span', { class: 'chat-dots', 'aria-hidden': 'true' }, h('span'), h('span'), h('span')),
    item.status || 'Thinking…', seconds >= 3 ? h('span', { class: 'chat-seconds' }, ` ${seconds} s`) : null);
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
  mic.disabled = Boolean(running);
  sendButton.classList.toggle('d-none', Boolean(running));
  stopButton.classList.toggle('d-none', !running);
  input.disabled = Boolean(running);
}

function handle(item, event) {
  if (event.type === 'chat') {
    if (chat.id && event.id !== chat.id) item.notices.push('(A new conversation: the app had forgotten the earlier one, so this answer doesn\'t know about it.)');
    chat.id = event.id;
  } else if (event.type === 'status') {
    item.status = event.text;
    item.lastEvent = Date.now();
  } else if (event.type === 'text') {
    item.status = null;
    item.lastText = Date.now();
    const last = item.parts.at(-1);
    if (last && last.kind === 'text') last.text += event.text; else item.parts.push({ kind: 'text', text: event.text });
  } else if (event.type === 'tool') {
    item.status = null;   // its result goes back to the model: thinking again
    item.lastEvent = Date.now();
    const last = item.parts.at(-1);
    if (last && last.kind === 'tools') last.labels.push(event.label); else item.parts.push({ kind: 'tools', labels: [event.label] });
  } else if (event.type === 'action') {
    item.parts.push({ kind: 'action', id: event.id, title: event.title, summary: event.summary, state: 'pending' });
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
  listening.recognition?.abort();
  const item = { role: 'assistant', parts: [], notices: [], error: null, usage: null, started: Date.now() };
  chat.items.push({ role: 'user', text: question }, item);
  const controller = new AbortController();
  setRunning({ item, controller });
  const ticking = setInterval(() => {   // the indicator comes back in a pause, and counts the seconds
    if (Date.now() - (item.lastText || 0) >= QUIET_MS - 500) renderSoon();
  }, 500);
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
    clearInterval(ticking);
    for (const key of ['status', 'started', 'lastText', 'lastEvent']) delete item[key];
    setRunning(null);
    save();
    render();
    if (!matchMedia('(pointer: coarse)').matches) input.focus();
    if (document.querySelector('#section-ai:not(.d-none)')) loadAssistantSettings().catch(() => {});
  }
}

async function newChat() {
  if (chat.running) return;
  if ('speechSynthesis' in window) speechSynthesis.cancel();
  reader.item = null;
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
if (Recognition) {   // not in Firefox: no button there (the phone keyboard's microphone still works)
  mic.append(icon(...MIC));
  mic.classList.remove('d-none');
  mic.addEventListener('click', listen);
}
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
  field('ai-search-col').classList.toggle('d-none', !service);
  if (!service) return;
  const searches = (settings.info.search_services || []).includes(service.id);
  field('ai-search').disabled = !searches;
  field('ai-search').checked = searches && settings.info.web_search;  // off where it can't, the choice kept
  field('ai-search-hint').textContent = searches
    ? 'For what the app can\'t answer, such as a plant\'s care: the service searches the web itself and links the pages. '
      + 'Each search is billed by the service (with Claude and OpenAI, about a cent).'
    : `${service.label} can't search the web here: it answers general questions from what the model knows.`;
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
  const searched = rows.some((r) => r.searches);
  field('ai-usage').replaceChildren(h('div', { class: 'mb-1' }, 'This month:'), h('table', { class: 'table table-sm w-auto mb-0' },
    h('thead', {}, h('tr', {}, h('th', {}, 'Service and model'), h('th', { class: 'text-end' }, 'Questions'),
      h('th', { class: 'text-end' }, 'Tokens read'), h('th', { class: 'text-end' }, 'Tokens written'),
      searched ? h('th', { class: 'text-end' }, 'Web searches') : null)),
    h('tbody', {}, rows.map((r) => h('tr', {}, h('td', {}, `${r.service} · ${r.model}`), h('td', { class: 'text-end' }, r.questions),
      h('td', { class: 'text-end' }, r.input_tokens.toLocaleString()), h('td', { class: 'text-end' }, r.output_tokens.toLocaleString()),
      searched ? h('td', { class: 'text-end' }, (r.searches || 0).toLocaleString()) : null)))));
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
  loadMcpKeys().catch(() => {});
}

function typed() {
  const service = field('ai-service').value;
  return { service, base_url: ['ollama', 'custom'].includes(service) ? field('ai-url').value.trim() : '', key: field('ai-key').value.trim() || null,
    web_search: field('ai-search').disabled ? settings.info.web_search : field('ai-search').checked };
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

// ------------------------------------------------------------------ Settings → Claude Desktop and Claude Code

const local = () => !state.status || state.status.access === 'local';
const withPassword = () => (local() ? {} : { headers: { 'X-HACoap-Password': field('mcp-password').value } });

async function loadMcpKeys() {
  field('mcp-password-col').classList.toggle('d-none', local());
  const st = await api('GET', '/api/remote-access', undefined, { quiet: true });
  const keys = (st.links || []).filter((link) => link.kind === 'ai');
  field('mcp-keys').replaceChildren(!keys.length ? h('span', { class: 'text-body-secondary' }, 'No key yet.')
    : h('ul', { class: 'list-unstyled mb-0' }, keys.map((key) => h('li', { class: 'd-flex align-items-center gap-2 py-1' },
      h('div', { class: 'flex-grow-1 text-truncate' }, h('b', {}, key.name),
        h('div', { class: 'text-body-secondary' }, `made ${when(key.created)}, `,
          key.last_used ? `last used ${when(key.last_used)} from ${key.address}` : 'never used yet')),
      h('button', { class: 'btn btn-sm btn-outline-danger text-nowrap', type: 'button', onclick: async (event) => {
        if (!await ask(`Revoke the key "${key.name}"? Claude stops reaching the fleet with it at once.`, { ok: 'Revoke', danger: true })) return;
        busy(event.target, async () => {
          await api('DELETE', `/api/remote-access/links/${encodeURIComponent(key.id)}`, undefined, withPassword());
          field('mcp-new').replaceChildren();
          loadMcpKeys().catch(() => {});
        });
      } }, 'Revoke')))));
}

// How to add it: Claude Code's command, and Claude Desktop's config (through the mcp-remote bridge,
// as Claude Desktop's own connectors call from Anthropic's servers, which can't reach a home network)
function mcpSetup(url, key) {
  const code = `claude mcp add --transport http --scope user ha-coap ${url} --header "Authorization: Bearer ${key}"`;
  const desktop = JSON.stringify({ mcpServers: { 'ha-coap': { command: 'npx',
    args: ['-y', 'mcp-remote', url, '--allow-http', '--transport', 'http-only', '--header', 'Authorization:${AUTH_HEADER}'],
    env: { AUTH_HEADER: `Bearer ${key}` } } } }, null, 2);
  const copy = (text) => h('button', { class: 'btn btn-sm btn-outline-secondary', type: 'button', onclick: async () => {
    try { await navigator.clipboard.writeText(text); notify('Copied', 'success', 2000); } catch { await showText('Copy it from here:', text); }
  } }, 'Copy');
  // The setup file (mcpsetup.js): this computer's kind first
  const windows = /Windows/i.test(navigator.userAgent);
  const download = (label, file, text, primary) => h('button', {
    class: `btn btn-sm ${primary ? 'btn-primary' : 'btn-outline-secondary'}`, type: 'button', onclick: () => {
      const link = h('a', { href: URL.createObjectURL(new Blob([text], { type: 'application/octet-stream' })), download: file });
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    } }, label);
  const forWindows = download('Setup for Windows (.cmd)', `${SETUP_NAME}.cmd`, windowsSetup(url, key), windows);
  const forUnix = download('Setup for Mac or Linux (.sh)', `${SETUP_NAME}.sh`, unixSetup(url, key), !windows);
  return [
    h('div', { class: 'mt-2 mb-1' }, h('b', {}, 'Claude Code, in one go'), ': on the computer it\'s for, download the setup and open it ',
      '(Windows), or run it in a terminal with ', h('code', {}, `sh ~/Downloads/${SETUP_NAME}.sh`), ' (Mac, Linux). ',
      'It installs Claude Code if it isn\'t there, puts it on the PATH, adds the fleet with this key, checks that the fleet ',
      'answers, then deletes itself (it holds the key). Windows may warn about a downloaded file: More info → Run anyway.'),
    h('div', { class: 'd-flex flex-wrap gap-2' }, windows ? [forWindows, forUnix] : [forUnix, forWindows]),
    h('div', { class: 'mt-2 mb-1' }, h('b', {}, 'Claude Code'), ', or by hand: run this once, in a terminal:'),
    h('div', { class: 'd-flex gap-2 align-items-start' }, h('pre', { class: 'mcp-snippet flex-grow-1 mb-0' }, code), copy(code)),
    h('div', { class: 'mt-2 mb-1' }, h('b', {}, 'Claude Desktop'), ': in Settings → Developer → Edit Config, put this in ',
      h('code', {}, 'claude_desktop_config.json'), ' (next to what\'s there already, under "mcpServers"), then quit and open ',
      'Claude Desktop again. It needs Node.js (nodejs.org) for the bridge, mcp-remote.'),
    h('div', { class: 'd-flex gap-2 align-items-start' }, h('pre', { class: 'mcp-snippet flex-grow-1 mb-0' }, desktop), copy(desktop)),
    h('div', { class: 'mt-2 text-body-secondary' }, 'Then ask Claude about your plants: "which plants need water?". ',
      'In Claude Code, /mcp shows whether it connected.'),
  ];
}

field('mcp-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const name = field('mcp-name').value.trim();
  if (!name) { notify('Name the key: which computer or app it\'s for', 'warning'); return; }
  busy(event.submitter, async () => {
    const made = await api('POST', '/api/remote-access/links', { name, kind: 'ai' }, withPassword());
    field('mcp-name').value = '';
    const key = made.link.key;
    const addresses = made.link.addresses.length ? made.link.addresses : [`${location.origin}/mcp`];
    // From another computer, its address on the network (the first other than this computer's own)
    const choice = h('select', { class: 'form-select form-select-sm w-auto', 'aria-label': 'The address Claude uses' },
      addresses.map((url) => h('option', { value: url }, url)));
    choice.value = addresses.find((url) => !url.includes('//127.0.0.1')) || addresses[0];
    const steps = h('div');
    const show = () => steps.replaceChildren(...mcpSetup(choice.value, key));
    choice.addEventListener('change', show);
    show();
    field('mcp-new').replaceChildren(h('div', { class: 'alert alert-info py-2 small' },
      h('div', { class: 'mb-2' }, h('b', {}, 'Copy it now: '), 'the key isn\'t shown again (make another if it\'s lost).'),
      h('div', { class: 'd-flex flex-wrap gap-2 align-items-center' }, 'Where Claude runs:', choice,
        h('span', { class: 'text-body-secondary' }, '(127.0.0.1: on this computer; the others: from another one)')),
      steps));
    loadMcpKeys().catch(() => {});
  });
});
