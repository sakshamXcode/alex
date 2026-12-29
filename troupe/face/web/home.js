// troupe home — A.L.E.X Home: 12-column widget canvas (drag / resize / pin / minimise / close,
// layout remembered), the ui_command executor shared by hand, typed and spoken commands, the command bar, and the
// shared transport (token, api, SSE, ?demo=1 synthetic backend) that control.js reuses.
import briefing from './widgets/briefing.js';
import clock from './widgets/clock.js';
import weather from './widgets/weather.js';
import news from './widgets/news.js';
import notifications from './widgets/notifications.js';
import agents from './widgets/agents.js';
import mail from './widgets/mail.js';
import system, { demoSnapshot, demoAct, demoSuggestion } from './widgets/system.js';
import spending from './widgets/spending.js';
import trackers from './widgets/trackers.js';

/* =================================================================== shared transport */
const qs = new URLSearchParams(location.search);
export const DEMO = qs.get('demo') === '1';
let token = qs.get('t') || '';
try {
  if (token) sessionStorage.setItem('troupe.token', token);
  token = sessionStorage.getItem('troupe.token') || token;
} catch (e) { /* storage blocked: keep the query token in memory */ }
if (qs.has('t')) { qs.delete('t'); try { history.replaceState(null, '', location.pathname + (qs.toString() ? '?' + qs : '') + location.hash); } catch (e) { /* file:// */ } }
export const getToken = () => token;
export const safeUrl = (u) => (/^https?:\/\//i.test(String(u || '')) ? String(u) : ''); // a link from a feed, a mail or a card: never javascript: or data:
export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { /* storage blocked */ } return null; };
export const ago = (ts) => { const s = (Date.now() - (typeof ts === 'number' ? ts * (ts < 1e12 ? 1000 : 1) : Date.parse(ts))) / 1000; if (!ts || Number.isNaN(s)) return ''; return s < 60 ? 'now' : s < 3600 ? `${Math.floor(s / 60)}m` : s < 86400 ? `${Math.floor(s / 3600)}h` : `${Math.floor(s / 86400)}d`; };
export const REDUCED = matchMedia('(prefers-reduced-motion: reduce)');
const $ = (id) => document.getElementById(id);
const EASE = 'cubic-bezier(.2,.7,.2,1)';

export async function api(path, { method = 'GET', body } = {}) {
  if (DEMO) return demo.handle(path, method, body);
  const res = await fetch(path, {
    method, cache: 'no-store',
    headers: { 'X-Troupe-Token': token, ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data = text; try { data = text ? JSON.parse(text) : null; } catch (e) { /* plain text */ }
  if (!res.ok) throw new Error((data && (data.reason || data.error)) || `${res.status} ${res.statusText}`);
  return data;
}

const subs = new Map(); let lastId = 0;
export function on(kind, fn) { if (!subs.has(kind)) subs.set(kind, new Set()); subs.get(kind).add(fn); return () => subs.get(kind).delete(fn); }
export function dispatch(ev) {
  if (!ev || typeof ev !== 'object') return;
  if (typeof ev.id === 'number') { if (ev.id <= lastId) return; lastId = ev.id; }
  for (const k of [ev.kind, '*']) for (const fn of subs.get(k) || []) { try { fn(ev); } catch (e) { console.error('handler', k, e); } }
}
export function banner(text, ok) { const b = $('banner'); if (!b) return; if (!text) { b.hidden = true; return; } b.textContent = text; b.classList.toggle('ok', !!ok); b.hidden = false; }

const KINDS = ['ui_command', 'widget_update', 'alex_state', 'transcript', 'clap', 'greeting', 'narration', 'sys_sample', 'sys_action', 'swarm', 'notification',
  'reply', 'job', 'speak', 'speak_stop', 'session_update', 'turn_end', 'approval_request', 'approval_result', 'question', 'answer', 'alert'];
let es = null, backoff = 1000, retryT = null, wasDown = false, page = '';
const PAGE_ID = Math.random().toString(36).slice(2, 12);
// page 'home' tells Face a Home window is open, so a later "Alex" focuses it instead of opening another.
export function connect(demoEvents = [], pageName = page) {
  page = pageName || '';
  if (DEMO) { window.__dispatch = (ev) => dispatch({ ...ev, id: ++demo.seq }); banner('Demo mode — synthetic data, no server', true); setTimeout(() => banner(''), 2600); demoEvents.forEach(([at, ev]) => setTimeout(() => dispatch({ ...ev, id: ++demo.seq, ts: new Date().toISOString() }), at)); return; }
  clearTimeout(retryT); if (es) es.close();
  es = new EventSource(`/api/stream?t=${encodeURIComponent(token)}&since=${lastId}${page ? `&page=${page}&cid=${PAGE_ID}` : ''}`);
  const h = (e) => { try { dispatch(JSON.parse(e.data)); } catch (err) { /* bad frame */ } };
  KINDS.forEach((k) => es.addEventListener(k, h)); es.onmessage = h;
  es.onopen = () => { backoff = 1000; if (wasDown) { banner('Back online', true); setTimeout(() => banner(''), 1800); wasDown = false; dispatch({ kind: 'face_reconnect' }); } };
  es.onerror = () => {
    es.close(); es = null; wasDown = true;
    banner(navigator.onLine === false ? 'Offline — reconnecting…' : `Live updates interrupted — retrying in ${Math.round(backoff / 1000)}s…`);
    retryT = setTimeout(() => connect(), backoff); backoff = Math.min(backoff * 2, 30000);
  };
}

addEventListener('pagehide', () => {
  if (page === 'home' && !DEMO) try { navigator.sendBeacon(`/api/alex/home_bye?t=${encodeURIComponent(token)}&cid=${PAGE_ID}`); } catch (e) { /* best effort */ }
});
addEventListener('visibilitychange', () => {
  if (!document.hidden && !DEMO && (!es || es.readyState === EventSource.CLOSED)) connect();
});

export function toast(text, tone = '', ms = 3600) {
  const box = $('toasts'); if (!box) return;
  const t = document.createElement('div'); t.className = `toast${tone ? ' ' + tone : ''}`; t.setAttribute('role', 'status'); t.textContent = text; box.appendChild(t);
  setTimeout(() => { t.animate([{ opacity: 1 }, { opacity: 0 }], { duration: REDUCED.matches ? 1 : 500 }).onfinish = () => t.remove(); }, ms);
}
export function confirmDlg(title, text, okLabel = 'Confirm', danger = false) {
  const d = $('dlg-confirm'); if (!d) return Promise.resolve(false);
  d.querySelector('h2').textContent = title; d.querySelector('p').textContent = text;
  const ok = d.querySelector('[value="ok"]'); ok.textContent = okLabel; ok.className = `btn ${danger ? 'danger' : 'acc'}`;
  d.returnValue = '';
  return new Promise((res) => { d.onclose = () => res(d.returnValue === 'ok'); d.showModal(); d.querySelector('[value="cancel"]').focus(); });
}

/* ---------- time-of-day accent + theme (shared with control.html) ---------- */
const STOPS = [[0, '#7F8CE0'], [5, '#8E8AE0'], [6.5, '#F4A988'], [9, '#F2B48E'], [11, '#6DB8F0'], [15, '#6DB8F0'], [17.5, '#A48BF0'], [20, '#8B86E6'], [24, '#7F8CE0']];
const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
export function accentFor(hour) {
  for (let i = 1; i < STOPS.length; i++) {
    const [h1, c1] = STOPS[i]; const [h0, c0] = STOPS[i - 1];
    if (hour <= h1) { const k = (hour - h0) / (h1 - h0 || 1); const a = rgb(c0), b = rgb(c1); return '#' + a.map((v, j) => Math.round(v + (b[j] - v) * k).toString(16).padStart(2, '0')).join(''); }
  }
  return STOPS[0][1];
}
export const hourNow = () => { const o = parseFloat(qs.get('hour')); if (!Number.isNaN(o)) return o; const d = new Date(); return d.getHours() + d.getMinutes() / 60; };
export const partOfDay = (h = hourNow()) => (h >= 5 && h < 12 ? 'morning' : h >= 12 && h < 17 ? 'afternoon' : h >= 17 && h < 22 ? 'evening' : 'night');
export function chrome({ onAccent = () => {} } = {}) {
  const tick = () => { document.documentElement.style.setProperty('--tod', accentFor(hourNow())); onAccent(); };
  tick(); setInterval(tick, 60000);
  const q = qs.get('theme'); const saved = q || store('troupe.theme') || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
  const set = (t) => { document.documentElement.dataset.theme = t; const b = $('btn-theme'); if (b) { b.innerHTML = t === 'light' ? '&#9728;' : '&#9789;'; b.setAttribute('aria-label', `Switch to ${t === 'light' ? 'dark' : 'light'} theme`); } };
  set(saved);
  $('btn-theme')?.addEventListener('click', () => { const t = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light'; store('troupe.theme', t); set(t); onAccent(); });
}
export const deskHref = () => (DEMO ? 'index.html?demo=1' : `/?t=${encodeURIComponent(token)}`);
export const controlHref = () => (DEMO ? 'control.html?demo=1' : 'control.html');
export const cosmosHref = () => (DEMO ? 'cosmos.html?demo=1' : 'cosmos.html');
export const homeHref = () => (DEMO ? 'home.html?demo=1' : 'home.html');

/* =================================================================== ?demo=1 backend (synthetic, no server) */
const iso = (minAgo) => new Date(Date.now() - minAgo * 60000).toISOString();
const demo = {
  seq: 0,
  settings: { name: 'Sam', city: 'Lisbon', lat: null, lon: null, stt_engine: 'browser', tts_engine: 'spd-say', ears_enabled: true, brain_enabled: true, weather_enabled: true, news_enabled: true, mail_route: 'off', daily_token_cap: 0, max_ai_workers: 3 },
  sessions: [
    { source: 'claude', id: 'demo-s1', title: 'Dark mode for settings', repo: 'acme-web', branch: 'main', live: true, state: 'working', ledger: { done: 4, total: 6 } },
    { source: 'claude', id: 'demo-s2', title: 'Refactor billing export', repo: 'acme-api', branch: 'feat/export', live: true, state: 'waiting', ledger: { done: 2, total: 5 } },
  ],
  widgets() {
    return {
      briefing: { text: 'Good morning. Two sessions are active and one is waiting on you; it is 22° and clear, with light rain after six. Dev news is busy with a Python point release.', points: ['acme-api · billing export wants your approval to push', 'acme-web · dark mode is 4 of 6 ledger lines done', 'Mail stays off until you choose a route'], at: iso(4) },
      weather: { city: 'Lisbon', units: '°C', now: { temp: 22, feels: 23, desc: 'Clear sky' }, rain_alert: 'Light rain likely after 18:00', at: iso(12),
        hours: ['10', '11', '12', '13', '14', '15', '16', '17'].map((t, i) => ({ t: `${t}:00`, temp: 22 + Math.round(Math.sin(i / 2) * 3), rain: i > 5 ? 40 + i * 5 : 0 })) },
      news: { at: iso(20), items: [
        { id: 'd1', title: 'Python 3.14.1 is out with a faster startup path', source: 'Hacker News', score: 812, comments: 214, url: 'https://news.ycombinator.com/' },
        { id: 'd2', title: 'Show HN: a tiny stdlib-only process monitor', source: 'Hacker News', score: 433, comments: 96, url: 'https://news.ycombinator.com/' },
        { id: 'd3', title: 'What we learned running agents on a laptop for a month', source: 'Hacker News', score: 301, comments: 150, url: 'https://news.ycombinator.com/' },
        { id: 'd4', title: 'React 20 release notes', source: 'Release feed', url: 'https://react.dev/' },
        { id: 'd5', title: 'CSS anchor positioning lands everywhere', source: 'Hacker News', score: 188, comments: 41, url: 'https://news.ycombinator.com/' },
      ] },
      agents: { sessions: this.sessions },
      notifications: { items: [
        { id: 'n1', source: 'acme-api', level: 'warn', text: 'Billing export wants to run git push origin feat/export.', at: iso(3), actions: [{ id: 'approve', label: 'Approve push', requires_tap: true, closes: true }, { id: 'open', label: 'Open in Desk' }] },
        { id: 'n2', source: 'weather', level: 'info', text: 'Light rain likely after 18:00.', at: iso(12) },
        { ...demoSuggestion(), at: iso(1) },
      ] },
    };
  },
  async handle(path, method, body) {
    (window.__calls = window.__calls || []).push([method, path, body]); // demo/test hook: what the page tried to send
    await new Promise((r) => setTimeout(r, 30));
    const p = new URL(path, location.href).pathname;
    if (p === '/api/alex/settings') { if (method === 'POST') Object.assign(this.settings, body || {}); return { ...this.settings }; }
    if (p === '/api/alex/widgets') return this.widgets();
    if (p === '/api/alex/spending') return { day: new Date().toISOString().slice(0, 10), users: {}, note: 'Demo only' };
    if (p === '/api/alex/open') return { ok: true, started: true };
    if (p === '/api/alex/say') return { kind: 'unknown' };
    if (p === '/api/alex/ui' || p === '/api/alex/event') return { ok: true };
    if (p === '/api/state') return { sessions: this.sessions };
    if (p === '/api/sys') return demoSnapshot();
    if (p === '/api/sys/action') return demoAct(body || {});
    throw new Error('not in demo');
  },
};
const HOME_DEMO_EVENTS = [
  [500, { kind: 'alex_state', data: { state: 'listening', text: 'heard three claps' } }],
  [600, { kind: 'clap', data: { count: 3 } }],
  [1300, { kind: 'transcript', data: { text: 'Alex', final: true } }],
  [1700, { kind: 'alex_state', data: { state: 'thinking', text: 'running the morning routine' } }],
  [1900, { kind: 'swarm', data: { workers: [{ id: 'w1', label: 'weather', state: 'done' }, { id: 'w2', label: 'news', state: 'running' }, { id: 'w3', label: 'agents', state: 'running' }] } }],
  [2300, { kind: 'greeting', data: { text: 'Good morning. One agent is waiting on you, 22° and clear. Your briefing is on screen.' } }],
  [2500, { kind: 'alex_state', data: { state: 'speaking', text: 'greeting' } }],
  [2700, { kind: 'ui_command', data: { action: 'focus', target: 'news', args: {} } }],
  [7000, { kind: 'swarm', data: { workers: [{ id: 'w1', label: 'weather', state: 'done' }, { id: 'w2', label: 'news', state: 'done' }, { id: 'w3', label: 'agents', state: 'done' }] } }],
  [7200, { kind: 'alex_state', data: { state: 'idle', text: '' } }],
  [8000, { kind: 'reply', data: { id: 'd1', stage: 'heard', text: 'What is the weather and what did the build do?' } }],
  [8300, { kind: 'reply', data: { id: 'd1', stage: 'thinking' } }],
  [8400, { kind: 'job', data: { id: 'j1', title: 'Checking the build', state: 'running', started: Date.now() / 1000 } }],
  [9300, { kind: 'reply', data: { id: 'd1', stage: 'text', text: 'It is 22 degrees and clear in Lisbon, ' } }],
  [9900, { kind: 'reply', data: { id: 'd1', stage: 'text', text: 'It is 22 degrees and clear in Lisbon, with light rain after six. The build is still running.' } }],
  [10200, { kind: 'alex_state', data: { state: 'speaking', text: 'reply' } }],
  [12500, { kind: 'job', data: { id: 'j1', title: 'Checking the build', state: 'done', started: Date.now() / 1000 - 4, summary: 'All 274 tests passed' } }],
  [12800, { kind: 'reply', data: { id: 'd1', stage: 'done', text: 'It is 22 degrees and clear in Lisbon, with light rain after six. The build finished: all 274 tests passed.' } }],
  [13000, { kind: 'alex_state', data: { state: 'idle', text: '' } }],
  [13500, { kind: 'reply', data: { id: 'd2', stage: 'error', text: 'I could not reach the news worker.' } }],
  [15000, { kind: 'ui_command', data: { action: 'listen', target: 'alex', args: { seconds: 6 } } }],
];

/* =================================================================== Home */
const DEFS = [briefing, clock, news, notifications, agents, weather, mail, system, spending, trackers];
// ALEX lives in the controller on top of the window (shell.js), not on this canvas.
const DEFAULT = { clock: [0, 0, 3, 4], briefing: [0, 4, 3, 5], news: [3, 0, 6, 5], agents: [3, 5, 6, 4], notifications: [9, 0, 3, 4], weather: [9, 4, 3, 5],
  mail: [0, 9, 4, 5], system: [4, 9, 4, 5], spending: [8, 9, 4, 5], trackers: [0, 14, 12, 6] };
const LAYOUT_V = 5; // bump when DEFAULT changes so an old saved arrangement does not keep a hole where ALEX was
const SPECIAL = { desk: ['desk', 'my desk', 'the desk', 'flow board', 'flow', 'chat', 'face', 'court'], control: ['control room', 'control', 'system monitor', 'task manager'], cosmos: ['cosmos', 'cosmos tab', 'cosmos screen', 'ecosystem', 'solar system'] };
const CLIENT = Math.random().toString(36).slice(2, 10);
const H = { L: {}, defs: {}, els: {}, mods: {}, cards: {}, data: {}, settings: {}, settingsOK: false, this: null, zoom: null, back: [], recent: new Map(), cardN: 0 };
const PHONE = matchMedia('(max-width: 1000px)'); // below this the canvas is stacked columns: no drag/resize
const clone = (o) => JSON.parse(JSON.stringify(o));

function defaultLayout() { const L = {}; for (const d of DEFS) { const [x, y, w, h] = DEFAULT[d.id] || [d.layout.x, d.layout.y, d.layout.w, d.layout.h]; L[d.id] = { x, y, w, h, min: false, pin: false, closed: false }; } return L; }
function sane(L) {
  const out = defaultLayout();
  for (const [id, v] of Object.entries(L || {})) {
    if (!out[id] || !v) continue;
    const w = Math.max(3, Math.min(12, v.w | 0 || out[id].w)); const h = Math.max(3, Math.min(14, v.h | 0 || out[id].h)); // never a postage-stamp widget
    out[id] = { x: Math.max(0, Math.min(12 - w, v.x | 0)), y: Math.max(0, v.y | 0), w, h, min: !!v.min, pin: !!v.pin, closed: !!v.closed };
  }
  return out;
}
// A saved/old layout that overlaps itself is ignored: the default wins.
function usable(L) {
  const live = Object.keys(L).filter((id) => !L[id].closed);
  for (let i = 0; i < live.length; i++) for (let j = i + 1; j < live.length; j++) if (hit(L[live[i]], L[live[j]])) return false;
  return true;
}

/* ---------- layout engine ---------- */
const eh = (it) => (it.min ? 1 : it.h);
const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + eh(b) && b.y < a.y + eh(a);
function settle(active) {
  const ids = Object.keys(H.L).filter((id) => !H.L[id].closed);
  const rank = (id) => (H.L[id].pin ? 1 : id === active ? 2 : 3);
  ids.sort((a, b) => rank(a) - rank(b) || H.L[a].y - H.L[b].y || H.L[a].x - H.L[b].x);
  const placed = [];
  for (const id of ids) { const it = H.L[id]; if (!it.pin) while (placed.some((p) => hit(it, H.L[p]))) it.y++; placed.push(id); }
  for (const id of [...ids].sort((a, b) => H.L[a].y - H.L[b].y)) { // gravity: float up into free space
    const it = H.L[id]; if (it.pin) continue;
    while (it.y > 0 && !ids.some((o) => o !== id && hit({ ...it, y: it.y - 1 }, H.L[o]))) it.y--;
  }
}
function place() {
  for (const [id, el] of Object.entries(H.els)) {
    const it = H.L[id]; if (!it) continue;
    el.hidden = it.closed;
    el.style.gridColumn = `${it.x + 1} / span ${it.w}`; el.style.gridRow = `${it.y + 1} / span ${eh(it)}`;
    el.style.order = String(it.y * 12 + it.x); el.style.setProperty('--h', it.h);
    el.classList.toggle('min', it.min); el.classList.toggle('pinned', it.pin); el.classList.toggle('is-this', H.this === id); el.classList.toggle('zoomed', H.zoom === id);
    el.querySelector('.pin')?.setAttribute('aria-pressed', String(it.pin));
    el.querySelector('.mini')?.setAttribute('aria-label', it.min ? 'Restore' : 'Minimise');
    const vis = !it.closed && !it.min; const m = H.mods[id];
    if (m && vis !== m._vis) { m._vis = vis; try { vis ? m.show?.() : m.hide?.(); } catch (e) { console.error(e); } }
  }
  $('scrim').hidden = !H.zoom;
  const closed = Object.keys(H.L).filter((id) => H.L[id].closed && H.defs[id]);
  $('btn-add').querySelector('b').textContent = closed.length ? String(closed.length) : '';
}
function flip(mutate) {
  const before = new Map();
  for (const [id, el] of Object.entries(H.els)) if (!el.hidden) before.set(id, el.getBoundingClientRect());
  mutate(); place(); if (H.afterPlace) { H.afterPlace(); H.afterPlace = null; } saveLayout();
  if (REDUCED.matches) return;
  for (const [id, el] of Object.entries(H.els)) {
    if (el.hidden) continue;
    const a = before.get(id), b = el.getBoundingClientRect();
    if (!a) { el.animate([{ opacity: 0, transform: 'scale(.97)' }, { opacity: 1, transform: 'none' }], { duration: 650, easing: EASE }); continue; }
    const dx = a.left - b.left, dy = a.top - b.top, sx = a.width / (b.width || 1), sy = a.height / (b.height || 1);
    if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(sx - 1) < 0.01 && Math.abs(sy - 1) < 0.01) continue;
    el.animate([{ transformOrigin: 'top left', transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})` }, { transformOrigin: 'top left', transform: 'none' }], { duration: 620, easing: EASE });
  }
}
let saveT = null;
function saveLayout() {
  clearTimeout(saveT);
  saveT = setTimeout(async () => {
    const items = {}; for (const [id, v] of Object.entries(H.L)) if (H.defs[id]) items[id] = v;
    const layout = { v: LAYOUT_V, ts: Date.now(), items };
    store('troupe.home.layout', JSON.stringify(layout));
    if (!H.settingsOK || DEMO) return;
    try { await saveSettings({ layout }); } catch (e) { /* the local copy is enough */ }
  }, 1200);
}
async function saveSettings(patch) {
  let cur = H.settings;
  try { cur = await api('/api/alex/settings'); } catch (e) { if (!H.settingsOK) throw e; }
  const next = { ...cur, ...patch }; await api('/api/alex/settings', { method: 'POST', body: next });
  const layoutOnly = Object.keys(patch).every((k) => k === 'layout');
  H.settings = next; if (!layoutOnly) refreshAll();
  return next;
}

/* ---------- names, "this" ---------- */
function special(t) { const s = String(t || '').toLowerCase().trim().replace(/^(the|my)\s+/, ''); for (const [k, v] of Object.entries(SPECIAL)) if (v.includes(s) || v.includes(`my ${s}`)) return k; return null; }
function resolve(t) {
  if (t == null || /^\s*(this|it|that|here|this one)?\s*$/i.test(String(t))) return H.this;
  const s = String(t).toLowerCase().trim().replace(/^(the|my)\s+/, '').replace(/\s+(widget|card|panel|screen)$/, '');
  if (H.L[s]) return s;
  const all = [...DEFS, ...Object.values(H.cards)];
  for (const d of all) if (d.id === s || d.title.toLowerCase() === s || (d.aliases || []).includes(s)) return d.id;
  for (const d of all) if ((d.aliases || []).some((a) => new RegExp(`\\b${a.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`).test(s))) return d.id;
  return null;
}
function setThis(id, tell) {
  if (!id || H.this === id) return; H.this = id;
  for (const [k, el] of Object.entries(H.els)) el.classList.toggle('is-this', k === id);
  if (tell) post({ action: 'focus', target: id, args: {} });
}
const name = (id) => (H.defs[id] || H.cards[id] || {}).title || id;

/* ---------- the executor: ui_command from SSE, typed commands, hand gestures ---------- */
function post(c) { if (DEMO) return; api('/api/alex/ui', { method: 'POST', body: { ...c, args: { ...(c.args || {}), from: CLIENT } } }).catch(() => { /* bus not wired yet; local action already done */ }); }
function remember() { H.back.push({ L: clone(H.L), zoom: H.zoom }); if (H.back.length > 30) H.back.shift(); }
function exec(c, hand = false) {
  if (!c || !c.action) return;
  const a = { ...(c.args || {}) };
  if (!hand) {
    if (a.from && a.from === CLIENT) return; // echo of our own hand command
    const sig = JSON.stringify([c.action, c.target || '', { ...a, from: undefined }]);
    if (H.recent.get(sig) > Date.now() - 1500) return; H.recent.set(sig, Date.now());
  }
  const act = String(c.action).toLowerCase();
  const sp = ['open', 'show', 'zoom'].includes(act) ? special(c.target) : null;
  if (sp === 'desk') { whisper('Opening your desk…'); setTimeout(() => { location.href = deskHref(); }, REDUCED.matches ? 0 : 350); return; }
  if (sp === 'control') { whisper('Opening the Control Room…'); setTimeout(() => { location.href = controlHref(); }, REDUCED.matches ? 0 : 350); return; }
  if (sp === 'cosmos') { whisper('Opening Cosmos…'); setTimeout(() => { location.href = cosmosHref(); }, REDUCED.matches ? 0 : 350); return; }
  if (act === 'back') { back(); if (hand) post(c); return; }
  if (act === 'layout') { layoutCmd(c.target, a); if (hand) post(c); return; }
  if (act === 'show' && (a.kind || a.data || a.text || a.title)) { showCard(a); if (hand) post(c); return; }
  const id = resolve(c.target);
  if (!id || !H.L[id]) { whisper(c.target ? `I can't find “${c.target}” on Home.` : 'Touch a widget first, then say “this”.'); return; }
  const it = H.L[id];
  const pinned = () => { whisper(`${name(id)} is pinned — unpin it first.`); };
  switch (act) {
    case 'focus': setThis(id); H.els[id].scrollIntoView({ behavior: REDUCED.matches ? 'auto' : 'smooth', block: 'nearest' }); break;
    case 'open': remember(); flip(() => { it.closed = false; it.min = false; settle(id); }); setThis(id); H.els[id].scrollIntoView({ behavior: 'smooth', block: 'nearest' }); break;
    case 'close': {
      if (it.pin) return pinned();
      remember(); if (H.zoom === id) H.zoom = null;
      const done = () => { if (H.cards[id]) { H.els[id].remove(); delete H.els[id]; delete H.L[id]; delete H.cards[id]; place(); } else flip(() => { it.closed = true; settle(); }); if (H.this === id) H.this = null; };
      if (REDUCED.matches) done(); else H.els[id].animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.96)' }], { duration: 380, easing: EASE }).onfinish = done;
      whisper(`Closed ${name(id)}. Say “open ${(H.defs[id]?.aliases || [id])[0]}” to bring it back.`);
      break;
    }
    case 'move': {
      if (it.pin) return pinned();
      if (a.screen) { whisper('Moving to another screen needs a second Home window there — drag the window for now.'); return; }
      remember();
      flip(() => {
        const nb = a.next_to || a.near ? resolve(a.next_to || a.near) : null;
        if (nb && H.L[nb] && nb !== id) { const o = H.L[nb]; it.closed = false; it.y = o.y; it.x = o.x + o.w + it.w <= 12 ? o.x + o.w : o.x - it.w >= 0 ? o.x - it.w : o.x; if (it.x === o.x) it.y = o.y + eh(o); }
        else if (a.x != null || a.y != null) { if (a.x != null) it.x = +a.x; if (a.y != null) it.y = +a.y; }
        else { const d = String(a.dir || a.direction || a.to || '').toLowerCase(); const step = +a.step || 0;
          if (d === 'left') it.x -= step || it.w; else if (d === 'right') it.x += step || it.w; else if (d === 'up' || d === 'top') it.y = d === 'top' ? 0 : it.y - (step || eh(it) + 1); else if (d === 'down' || d === 'bottom') it.y += step || eh(it) + 1; }
        it.x = Math.max(0, Math.min(12 - it.w, it.x | 0)); it.y = Math.max(0, it.y | 0); settle(id);
      });
      setThis(id); break;
    }
    case 'resize': case 'zoom': {
      if (act === 'zoom' && !['in', 'out', 'bigger', 'smaller'].includes(String(a.level || a.size || '').toLowerCase()) && a.w == null) { zoomTo(H.zoom === id && a.toggle ? null : id); break; }
      if (a.min != null || a.minimise != null) { remember(); flip(() => { it.min = !!(a.min ?? a.minimise); settle(id); }); setThis(id); break; }
      if (it.pin) return pinned();
      remember();
      flip(() => {
        const sz = String(a.size || a.level || '').toLowerCase(); const k = +a.delta || (['bigger', 'in', 'larger', 'grow'].includes(sz) ? 1 : ['smaller', 'out', 'shrink'].includes(sz) ? -1 : 0);
        if (a.w != null) it.w = +a.w; if (a.h != null) it.h = +a.h;
        if (k) { it.w += k; it.h += k; }
        it.min = false; it.w = Math.max(2, Math.min(12, it.w | 0)); it.h = Math.max(2, Math.min(14, it.h | 0)); it.x = Math.min(it.x, 12 - it.w); settle(id);
      });
      setThis(id); break;
    }
    case 'show': zoomTo(id); break;
    default: whisper(`I don't know how to “${c.action}” yet.`); return;
  }
  if (hand) post({ action: act, target: id, args: a });
}
function zoomTo(id) {
  remember();
  flip(() => { H.zoom = id; if (id) { H.L[id].closed = false; H.L[id].min = false; } });
  if (id) { setThis(id); H.mods[id]?.show?.(); }
}
function back() {
  const s = H.back.pop();
  if (!s) { if (H.zoom) flip(() => { H.zoom = null; }); else whisper('Nothing to go back to.'); return; }
  flip(() => { for (const id of Object.keys(s.L)) if (H.L[id]) Object.assign(H.L[id], s.L[id]); H.zoom = s.zoom && H.L[s.zoom] ? s.zoom : null; });
}
function layoutCmd(target, a) {
  remember();
  flip(() => {
    if (a.preset === 'default' || a.preset === 'reset' || a.reset) { const d = defaultLayout(); for (const id of Object.keys(d)) H.L[id] = d[id]; H.zoom = null; return; }
    if (a.pin != null) { const id = resolve(target); if (id) H.L[id].pin = !!a.pin; return; }
    if (Array.isArray(a.keep)) { const keep = new Set(a.keep.map(resolve).filter(Boolean)); for (const id of Object.keys(H.L)) if (!H.L[id].pin) H.L[id].closed = !keep.has(id); settle(); return; }
    const items = a.items || a.layout; if (items && typeof items === 'object') { const L = sane({ ...H.L, ...items }); for (const id of Object.keys(L)) if (H.L[id]) Object.assign(H.L[id], L[id]); settle(); }
  });
}

/* ---------- ad-hoc cards (ui show) ---------- */
function showCard(a) {
  const id = `card-${++H.cardN}`; const title = a.title || a.kind || 'From ALEX';
  H.cards[id] = { id, title, aliases: [String(title).toLowerCase(), 'card', 'result'] };
  H.L[id] = { x: 0, y: 0, w: Math.max(3, +a.w || 4), h: Math.max(3, +a.h || 4), min: false, pin: false, closed: false };
  const el = frame(id, title); $('canvas').appendChild(el);
  const d = a.data || {}; const items = d.items || a.items || [];
  el.querySelector('.w-body').innerHTML = `${a.text || d.text ? `<p style="margin:0 0 8px;font-weight:300;font-size:16px">${esc(a.text || d.text)}</p>` : ''}
    ${items.length ? `<ul class="list">${items.map((x) => `<li>${safeUrl(x.url) ? `<a class="item-t" href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(x.title || x.url)}</a>` : `<span class="item-t">${esc(x.title || x.text || x)}</span>`}${x.summary ? `<div class="muted small">${esc(x.summary)}</div>` : ''}</li>`).join('')}</ul>` : ''}
    <div class="item-a">${(a.actions || []).map((x, i) => (x.requires_tap ? `<button class="btn tap" data-a="${i}">Tap to confirm · ${esc(x.label || x.id)}</button>` : `<button class="btn" data-a="${i}">${esc(x.label || x.id)}</button>`)).join('')}</div>`;
  el.querySelector('.w-body').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-a]'); if (!b) return; const x = (a.actions || [])[+b.dataset.a]; b.disabled = true;
    try { const r = await act({ id: a.id || id, text: title }, x); if (r != null) toast(r, 'good'); else b.disabled = false; } catch (err) { toast(`Failed: ${err.message}`, 'bad'); b.disabled = false; }
  });
  remember(); flip(() => settle(id)); setThis(id);
}

/* ---------- confirmed actions (always an on-screen tap) ---------- */
async function act(n, a) {
  const s = a.pid != null ? a : a.sys;
  if (s && s.pid != null) {
    const verb = String(s.action || 'stop').replace('_', ' ');
    if (!(await confirmDlg(`${verb[0].toUpperCase() + verb.slice(1)} process ${s.pid}?`, `${n.text || ''} Only your tap confirms this — voice cannot.`, verb[0].toUpperCase() + verb.slice(1), /stop/.test(verb)))) return null;
    const r = await api('/api/sys/action', { method: 'POST', body: { pid: s.pid, start: s.start, action: s.action } });
    return r && r.ok ? `Done — ${r.reason || verb}` : `Refused — ${(r && r.reason) || 'no reason given'}`;
  }
  if (a.id === 'open' || a.action === 'open_desk') { location.href = deskHref(); return null; }
  const big = /^ALEX_(APPROVE|DENY) (\S+)$/.exec(String(a.say || ''));
  if (big) {   // big-work hold: only this on-screen tap releases it (never voice)
    await api('/api/alex/approve', { method: 'POST', body: { id: big[2], decision: big[1] === 'DENY' ? 'deny' : 'approve', via: 'tap' } });
    return big[1] === 'DENY' ? 'Cancelled' : 'Started — ALEX is on it';
  }
  await api('/api/alex/event', { method: 'POST', body: { kind: 'notification_action', source: 'home', data: { id: n.id, action: a.id || a.action, tapped: true } } });
  return `Sent — ${a.label || a.id}`;
}

/* ---------- command bar: typed (and orb) text ---------- */
function grammar(text) {
  let t = text.toLowerCase().replace(/[.!?]+$/, '').replace(/^(hey |ok )?alex[,:]?\s*/, '').trim();
  let m;
  if (/^(go |take me )?back$|^undo$/.test(t)) return { action: 'back' };
  if ((m = t.match(/^(?:open|show|go to|switch to)\s+(?:my\s+)?(desk|flow board|flow|chat|control room|system monitor)$/))) return { action: 'open', target: m[1] };
  if ((m = t.match(/^(?:full ?screen|maximi[sz]e)\s+(.+)$/))) return { action: special(m[1]) ? 'open' : 'zoom', target: m[1] };
  if ((m = t.match(/^reset( the)? layout$|^default layout$/))) return { action: 'layout', args: { preset: 'default' } };
  if ((m = t.match(/^(?:clear|close) everything except (.+)$/))) return { action: 'layout', args: { keep: m[1].split(/\s*(?:,|and)\s*/) } };
  if ((m = t.match(/^(?:put|move) (.+?) next to (.+)$/))) return { action: 'move', target: m[1], args: { next_to: m[2] } };
  if ((m = t.match(/^move(?: (.+?))? (?:to the )?(left|right|up|down|top|bottom)$/))) return { action: 'move', target: m[1], args: { dir: m[2] } };
  if ((m = t.match(/^(?:close|remove|hide)(?: (.+))?$/))) return { action: 'close', target: m[1] };
  if ((m = t.match(/^(?:open|show|bring back)\s+(.+)$/))) return { action: 'open', target: m[1] };
  if ((m = t.match(/^(?:zoom|enlarge)(?: in)?(?: on)?(?: (.+))?$/))) return { action: 'zoom', target: m[1] };
  if ((m = t.match(/^(?:make )?(.+?)?\s*(bigger|larger|smaller)$/))) return { action: 'resize', target: m[1] && m[1] !== 'this' ? m[1] : null, args: { size: m[2] === 'larger' ? 'bigger' : m[2] } };
  if ((m = t.match(/^minimi[sz]e(?: (.+))?$/))) return { action: 'resize', target: m[1], args: { min: true } };
  if ((m = t.match(/^(?:restore|expand)(?: (.+))?$/))) return { action: 'resize', target: m[1], args: { min: false } };
  if ((m = t.match(/^(un)?pin(?: (.+))?$/))) return { action: 'layout', target: m[2] || 'this', args: { pin: !m[1] } };
  if ((m = t.match(/^focus(?: on)? (.+)$/))) return { action: 'focus', target: m[1] };
  return null;
}
/* ---------- fast path (client side): obvious local commands run the moment they are heard ---------- */
function fastKind(raw) {
  const t = String(raw || '').toLowerCase().replace(/[.!?,]+/g, ' ').replace(/\s+/g, ' ').trim().replace(/^(?:hey |ok )?alex\b\s*/, '').replace(/^please\s+/, '').trim();
  if (!t) return null; let m;
  if (/^(?:stop|wait|hold on|be quiet|stop talking)$/.test(t)) return { k: 'stop' };
  if (/^(?:what time is it|what(?:'s| is) the time|tell me the time)$/.test(t)) return { k: 'time' };
  if (/^(?:what(?:'s| is) (?:the|today's) date|what day is it)$/.test(t)) return { k: 'date' };
  if (/^(?:refresh|update) (?:the )?(?:news|weather)$/.test(t) || /^read (?:me )?(?:the )?(?:news|weather|temperature)$/.test(t) || /^(?:what(?:'s| is)|how(?:'s| is)) the (?:weather|temperature)(?: like| today)?$/.test(t)) return { k: 'skill' };
  if (/^mute(?: (?:the )?(?:mic|microphone|alex))?$/.test(t)) return { k: 'mute' };
  if (/^(?:open )?(?:the )?talk screen$/.test(t)) return { k: 'talk' };
  if ((m = t.match(/^(open|close|zoom|minimi[sz]e|show|hide)(?: in)?(?: on)?(?: the| my)? (.+)$/))) {
    const target = m[2]; if (!special(target) && !resolve(target)) return null; // only when the widget is certain
    const v = m[1]; const action = v === 'close' || v === 'hide' ? 'close' : v === 'zoom' ? 'zoom' : v.startsWith('minimi') ? 'resize' : 'open';
    return { k: 'screen', cmd: { action, target, args: action === 'resize' ? { min: true } : {} } };
  }
  return null;
}
function fastRun(d, original) {
  const A = H.mods.alex; A?.line?.('you', original);
  const tell = (extra = {}) => say(original, { fast: true, ...extra }).catch?.(() => {});
  const line = (t) => A?.line?.('alex', t);
  switch (d.k) {
    case 'stop': A?.hush?.(); tell(); break;
    case 'time': line(`It's ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })}.`); tell({ silent_ok: true }); break;
    case 'date': line(`Today is ${new Date().toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' })}.`); tell({ silent_ok: true }); break;
    case 'screen': exec(d.cmd); line('Done.'); tell({ silent_ok: true }); break;
    case 'talk': exec({ action: 'zoom', target: 'alex' }); line('Done.'); tell({ silent_ok: true }); break;
    case 'mute': if (!H.settings.muted) A?.toggleMute?.(); line('Muted.'); tell({ silent_ok: true }); break;
    default: tell(); // skills (news, weather, refresh): the server answers at once
  }
}
let whisperT = null;
function whisper(text, ms = 4200) {
  const w = $('whisper'); w.textContent = text; w.hidden = false; w.style.animation = 'none'; void w.offsetWidth; w.style.animation = '';
  clearTimeout(whisperT); whisperT = setTimeout(() => { w.hidden = true; }, ms);
}
async function say(text, extra = {}) {
  text = String(text || '').trim(); if (!text) return;
  H.mods.alex?.line?.('you', text); // typed or spoken: the You bubble appears at once
  const local = grammar(text);
  if (local && (local.action === 'open' && special(local.target) || local.action === 'back')) { exec(local); return; }
  if (DEMO) {
    if (local) { exec(local); return; }
    if (extra.item) { showCard({ title: 'More on this story', text: `Demo: in live mode ALEX starts a research worker on “${text.replace(/^find more on this news:\s*/, '')}” and its findings land here.` }); return; }
    whisper('Demo: in live mode this goes to ALEX. Try “zoom news”, “close weather”, “move this left” or “open my desk”.'); return;
  }
  try {
    const r = await api('/api/alex/say', { method: 'POST', body: { text, focus: H.this, ...extra } });
    if (r && r.kind === 'ui' && r.command) exec(r.command);
    else if (r && r.kind === 'brain' && r.forwarded !== false) { if (r.text && r.text.trim().toLowerCase() !== text.toLowerCase()) H.mods.alex?.line?.('alex', r.text); else if (!r.text) H.mods.alex?.line?.('alex', 'ALEX is on it…'); } // never show the user's own words back as ALEX
    else if (r && ['skill', 'opened', 'focused', 'city', 'refresh'].includes(r.kind)) { if (!r.text || r.text.trim().toLowerCase() !== text.toLowerCase()) H.mods.alex?.line?.('alex', r.text || 'On it…'); }
    else if (local) exec(local);
    else whisper((r && r.text) || (H.settings.brain_enabled ? 'I didn’t catch that.' : 'ALEX’s brain is off — I understand screen commands like “zoom news” or “close weather”.'));
  } catch (e) { if (local) exec(local); else whisper(`ALEX isn’t reachable (${e.message}). Screen commands still work.`); }
}

/* ---------- narration: what ALEX is saying, and the news item being read ---------- */
function narration(d) {
  const box = $('narration'); if (!box) return;
  document.querySelectorAll('[data-reading]').forEach((el) => { el.removeAttribute('data-reading'); el.style.outline = ''; el.style.background = ''; });
  if (d.stopped || !d.text) { box.hidden = true; H.mods.alex?.caption?.(null); return; }
  $('narr-title').textContent = d.title || 'ALEX';
  $('narr-text').textContent = d.text;
  const det = $('narr-detail'); det.textContent = d.detail || ''; det.hidden = !d.detail;
  box.hidden = false; H.mods.alex?.caption?.(d);
  if (d.widget && H.els[d.widget]) {
    if (H.L[d.widget]?.closed) exec({ action: 'open', target: d.widget });
    const li = d.index != null ? H.els[d.widget].querySelector(`li[data-i="${+d.index}"]`) : null;
    if (li) { li.setAttribute('data-reading', '1'); li.style.outline = '2px solid var(--accent, #7aa2ff)'; li.style.background = 'color-mix(in srgb, var(--accent, #7aa2ff) 12%, transparent)'; li.scrollIntoView({ block: 'nearest', behavior: REDUCED.matches ? 'auto' : 'smooth' }); }
  }
}

/* ---------- widget frames + hand gestures ---------- */
function frame(id, title) {
  const def = H.defs[id] || H.cards[id] || {};
  const el = document.createElement('section'); el.className = 'w'; el.id = `w-${id}`; el.dataset.id = id; el.tabIndex = 0;
  el.setAttribute('aria-label', `${title} widget`);
  el.innerHTML = `<header class="w-head"><span class="w-title">${esc(title)}<i>say “${esc((def.aliases || [id])[0])}”</i></span>
    <div class="w-tools"><button class="pin" aria-pressed="false" aria-label="Pin" title="Pin (lock place)">&#9675;</button><button class="mini" aria-label="Minimise" title="Minimise">&#8211;</button>
    <button class="zoom" aria-label="Zoom" title="Zoom">&#10530;</button><button class="close" aria-label="Close" title="Close">&#215;</button></div></header>
    <div class="w-body"></div><div class="w-resize" aria-hidden="true"></div>`;
  el.addEventListener('pointerdown', () => setThis(id, true), true);
  el.addEventListener('focusin', () => setThis(id, true));
  el.querySelector('.w-tools').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return; const it = H.L[id];
    if (b.classList.contains('pin')) exec({ action: 'layout', target: id, args: { pin: !it.pin } }, true);
    if (b.classList.contains('mini')) exec({ action: 'resize', target: id, args: { min: !it.min } }, true);
    if (b.classList.contains('zoom')) exec(H.zoom === id ? { action: 'back' } : { action: 'zoom', target: id }, true);
    if (b.classList.contains('close')) exec({ action: 'close', target: id }, true);
  });
  el.addEventListener('keydown', (e) => {
    if (e.target !== el || !e.altKey) return;
    const dir = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' }[e.key]; if (!dir) return;
    e.preventDefault(); const it = H.L[id];
    if (e.shiftKey) exec({ action: 'resize', target: id, args: { w: it.w + (dir === 'right') - (dir === 'left'), h: it.h + (dir === 'down') - (dir === 'up') } }, true);
    else exec({ action: 'move', target: id, args: { dir, step: 1 } }, true);
  });
  drag(el, id, el.querySelector('.w-head'), 'move'); drag(el, id, el.querySelector('.w-resize'), 'size');
  return el;
}
function grid() {
  const cv = $('canvas'), cs = getComputedStyle(cv), r = cv.getBoundingClientRect();
  const pl = parseFloat(cs.paddingLeft), pr = parseFloat(cs.paddingRight), pt = parseFloat(cs.paddingTop), gap = parseFloat(cs.columnGap) || 18;
  const row = parseFloat(cs.gridAutoRows) || 64; const colStep = (r.width - pl - pr + gap) / 12;
  return { x0: r.left + pl, y0: r.top + pt, colStep, rowStep: row + gap, gap };
}
function drag(el, id, handle, mode) {
  handle.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || PHONE.matches || H.zoom === id || e.target.closest('button')) return;
    const it = H.L[id]; if (it.pin) return;
    e.preventDefault(); handle.setPointerCapture(e.pointerId);
    const g = grid(), r0 = el.getBoundingClientRect(), sx = e.clientX, sy = e.clientY, ghost = $('ghost');
    let nx = it.x, ny = it.y, nw = it.w, nh = eh(it), moved = false;
    el.classList.add('dragging'); ghost.hidden = false;
    const mv = (ev) => {
      const dx = ev.clientX - sx, dy = ev.clientY - sy; if (!moved && Math.hypot(dx, dy) < 4) return; moved = true;
      if (mode === 'move') {
        el.style.transform = `translate(${dx}px, ${dy}px)`;
        nx = Math.max(0, Math.min(12 - it.w, Math.round((r0.left + dx - g.x0) / g.colStep))); ny = Math.max(0, Math.round((r0.top + dy - g.y0) / g.rowStep));
      } else {
        el.style.width = `${Math.max(120, r0.width + dx)}px`; el.style.height = `${Math.max(80, r0.height + dy)}px`;
        nw = Math.max(2, Math.min(12 - it.x, Math.round((r0.width + dx + g.gap) / g.colStep))); nh = Math.max(2, Math.min(14, Math.round((r0.height + dy + g.gap) / g.rowStep)));
      }
      ghost.style.gridColumn = `${nx + 1} / span ${nw}`; ghost.style.gridRow = `${ny + 1} / span ${nh}`;
    };
    const up = () => {
      handle.removeEventListener('pointermove', mv); handle.removeEventListener('pointerup', up); handle.removeEventListener('pointercancel', up);
      ghost.hidden = true; el.classList.remove('dragging');
      if (!moved) return;
      H.afterPlace = () => { el.style.transform = ''; el.style.width = ''; el.style.height = ''; }; // flip glides from the drop point
      exec(mode === 'move' ? { action: 'move', target: id, args: { x: nx, y: ny } } : { action: 'resize', target: id, args: { w: nw, h: nh } }, true);
      if (H.afterPlace) { H.afterPlace(); H.afterPlace = null; }
    };
    ghost.style.gridColumn = `${nx + 1} / span ${nw}`; ghost.style.gridRow = `${ny + 1} / span ${nh}`;
    handle.addEventListener('pointermove', mv); handle.addEventListener('pointerup', up); handle.addEventListener('pointercancel', up);
  });
}

/* ---------- data + switches ---------- */
const DEFAULTS = { name: '', city: '', lat: null, lon: null, ears_enabled: false, brain_enabled: false, weather_enabled: false, news_enabled: false, mail_route: 'off' };
function refresh(id) {
  const def = H.defs[id], m = H.mods[id]; if (!def || !m) return;
  const body = H.els[id].querySelector('.w-body'); const d = H.data[id] ?? null;
  const off = def.off ? def.off(H.settings, d) : null;
  if (off) {
    m._off = true;
    body.innerHTML = `<div class="off"><b>Off — turn on in settings</b><span>${esc(off.why || '')}</span>
      <span>It needs:</span><ul>${(off.needs || []).filter(Boolean).map((x) => `<li>${esc(x)}</li>`).join('')}</ul>${off.how ? `<code>${esc(off.how)}</code>` : ''}</div>`;
    return;
  }
  if (m._off || d !== null || m._first == null) { m._off = false; m._first = 1; try { m.update?.(d); } catch (e) { console.error(id, e); } }
}
/* R15: unmistakable banner while the microphone is muted; cleared when settings.muted turns false */
function muteBar() {
  const m = !!H.settings.muted, bar = $('mutebar'); if (bar) bar.hidden = !m;
  document.body.classList.toggle('is-muted', m);
}
function refreshAll() { muteBar(); for (const d of DEFS) { try { H.mods[d.id]?.settings?.(H.settings); } catch (e) { console.error(e); } refresh(d.id); } greet(); }
function greet() {
  const n = H.settings.name; const part = partOfDay();
  $('hello').innerHTML = `Good ${part}${n ? `, <b>${esc(n)}</b>` : ''}.`;
  $('hello-sub').textContent = new Date().toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' }) + (DEMO ? ' · demo' : '');
}
const ALIAS_DATA = { dev_news: 'news', devnews: 'news', notes: 'notifications', notification: 'notifications', sessions: 'agents' };

async function boot() {
  chrome({});
  for (const d of DEFS) H.defs[d.id] = d;
  let saved = null; try { saved = JSON.parse(store('troupe.home.layout') || 'null'); } catch (e) { /* bad json */ }
  if (saved && saved.v !== LAYOUT_V) saved = null;
  H.L = sane(saved && saved.items); if (!usable(H.L)) H.L = defaultLayout(); settle();
  const cv = $('canvas');
  for (const d of DEFS) {
    const el = frame(d.id, d.title); H.els[d.id] = el; cv.appendChild(el);
  }
  place();
  const ctx = () => ({
    api, esc, safeUrl, toast, store, ago, on, exec, say, fastKind, fastRun, token: getToken, demo: DEMO, deskHref, controlHref, act,
    settings: () => H.settings, saveSettings, data: (k) => H.data[k],
    event: (kind, data) => { if (DEMO) { if (kind === 'alex_state') dispatch({ kind, data, id: ++demo.seq }); return; } api('/api/alex/event', { method: 'POST', body: { kind, source: 'home', data } }).catch((e) => toast(`Could not tell ALEX: ${e.message}`, 'bad')); },
    greetLine: () => `Good ${partOfDay()}. Say “Alex, wake up” to wake me.`,
  });
  for (const d of DEFS) { try { H.mods[d.id] = d.mount(H.els[d.id].querySelector('.w-body'), ctx()) || {}; } catch (e) { console.error('mount', d.id, e); H.mods[d.id] = {}; } }
  place(); H.this = null;
  H.settings = { ...DEFAULTS };
  try { H.settings = { ...DEFAULTS, ...(await api('/api/alex/settings')) }; H.settingsOK = true; } catch (e) { /* switches unknown → everything stays off */ }
  const srv = H.settings.layout;
  if (srv && srv.items && srv.v === LAYOUT_V && (!saved || (srv.ts || 0) > (saved.ts || 0))) { const L2 = sane(srv.items); if (usable(L2)) { H.L = L2; settle(); place(); } }
  try { const w = await api('/api/alex/widgets'); for (const [k, v] of Object.entries(w || {})) H.data[ALIAS_DATA[k] || k] = v; } catch (e) { /* widgets fill in from widget_update */ }
  refreshAll();
  $('btn-unmute')?.addEventListener('click', async (e) => {
    const b = e.currentTarget; b.disabled = true;
    try { await saveSettings({ muted: false }); H.mods.alex?.setMuted?.(false); } catch (err) { toast(`Could not unmute: ${err.message}`, 'bad'); }
    b.disabled = false; muteBar();
  });
  if (!DEMO) setInterval(async () => { // settings poll: another screen or the CLI may flip the mute
    if (document.hidden) return;
    try { const s = await api('/api/alex/settings'); if (!!s.muted !== !!H.settings.muted) { H.settings = { ...H.settings, ...s }; refreshAll(); } } catch (e) { /* keep last */ }
  }, 6000);
  on('alex_state', (ev) => { const d = ev.data || {}; if (d.state === 'muted' && !H.settings.muted) { H.settings = { ...H.settings, muted: true }; muteBar(); } });
  on('widget_update', (ev) => { const d = ev.data || {}; const k = ALIAS_DATA[d.widget] || d.widget; if (!k) return; H.data[k] = d.data; refresh(k); });
  on('narration', (ev) => narration(ev.data || {}));
  
  on('alex_state', (ev) => { const d = ev.data || {}; if (d.state === 'listening' && $('narration') && !$('narration').hidden && $('narr-text').textContent) $('narr-title').textContent = 'Listening…'; });
  $('narr-stop')?.addEventListener('click', () => say('stop'));
  on('ui_command', (ev) => { const d = ev.data && ev.data.action ? ev.data : ev; if (d.action === 'listen' || d.action === 'goto' || d.action === 'mute' || d.target === 'alex') return; /* for ALEX's controller, not a widget */ if (d.requires_tap && d.action !== 'show') { showCard({ title: 'ALEX asks', text: `ALEX wants to ${d.action} ${d.target || ''}. Tap to allow.`, actions: [{ ...(d.args || {}), id: d.action, label: d.action, requires_tap: true }] }); return; } exec(d); });
  on('face_reconnect', async () => { try { const w = await api('/api/alex/widgets'); for (const [k, v] of Object.entries(w || {})) { H.data[ALIAS_DATA[k] || k] = v; refresh(ALIAS_DATA[k] || k); } } catch (e) { /* keep last */ } });

  $('scrim').addEventListener('click', () => exec({ action: 'back' }, true));
  addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && H.zoom) { e.preventDefault(); exec({ action: 'back' }, true); }
    if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) { e.preventDefault(); $('cmd-input').focus(); }
    if (e.metaKey && e.key.toLowerCase() === 'm') { e.preventDefault(); H.mods.alex?.toggleMute?.(); }
  });
  $('cmd').addEventListener('submit', (e) => { e.preventDefault(); const i = $('cmd-input'); const t = i.value; i.value = ''; if (t.trim()) say(t); });
  $('btn-desk').href = deskHref(); $('btn-control').href = controlHref();
  $('btn-reset').addEventListener('click', () => exec({ action: 'layout', args: { preset: 'default' } }, true));
  const menu = $('add-menu');
  $('btn-add').addEventListener('click', (e) => {
    e.stopPropagation(); if (!menu.hidden) { menu.hidden = true; return; }
    const closed = DEFS.filter((d) => H.L[d.id].closed);
    menu.innerHTML = closed.length ? closed.map((d) => `<button data-id="${d.id}">${esc(d.title)}<small>say “open ${esc(d.aliases[0])}”</small></button>`).join('') : '<button disabled>Every widget is open<small>close one with ×</small></button>';
    const r = $('btn-add').getBoundingClientRect(); menu.style.top = `${r.bottom + 8 + scrollY}px`; menu.style.left = `${Math.max(8, Math.min(innerWidth - 240, r.left))}px`; menu.hidden = false;
  });
  menu.addEventListener('click', (e) => { const b = e.target.closest('[data-id]'); if (b) { menu.hidden = true; exec({ action: 'open', target: b.dataset.id }, true); } });
  addEventListener('click', (e) => { if (!menu.hidden && !menu.contains(e.target)) menu.hidden = true; });
  PHONE.addEventListener?.('change', place);
  connect(HOME_DEMO_EVENTS, 'home');
  if (DEMO) setTimeout(() => dispatch({ kind: 'notification', id: ++demo.seq, data: { id: 'n4', source: 'alex', level: 'info', text: 'Morning routine finished in 6 s — 3 workers, 0 AI tokens.', at: new Date().toISOString() } }), 3000);
}

if (document.getElementById('canvas')) boot();
