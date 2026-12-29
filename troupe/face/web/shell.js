// ALEX's permanent controller: the only place he listens and speaks. This page never navigates; the Face
// screens change behind it, in the frame. The listening and voice engine is widgets/alex.js, mounted here.
import voice from './widgets/alex.js';

const PAGES = { home: '/home', desk: '/', control: '/control', cosmos: '/cosmos', guide: '/guide', live: '/live' };
const $ = (id) => document.getElementById(id);
const dock = $('dock'), frame = $('screen');

const qs = new URLSearchParams(location.search);
let token = qs.get('t') || '';
try {
  token = token || sessionStorage.getItem('troupe.token') || '';
  sessionStorage.setItem('troupe.token', token);
  sessionStorage.setItem('alex.window', '1');
} catch (e) { /* storage blocked */ }
if (qs.has('t')) history.replaceState(null, '', location.pathname);

async function api(path, { method = 'GET', body } = {}) {
  const res = await fetch(path, {
    method, cache: 'no-store', headers: { 'X-Troupe-Token': token, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
const post = (path, body) => api(path, { method: 'POST', body }).catch((e) => line('alex', `Face did not take that: ${e.message}`));

/* ---------- the screen behind ---------- */
let screen = '', next = '';
const mark = () => document.querySelectorAll('[data-screen]').forEach((b) => b.setAttribute('aria-current', String(b.dataset.screen === screen)));
const report = () => { if (screen) post('/api/alex/screen', { screen }); };
function show(name) {
  if (!PAGES[name] || name === screen) return;
  screen = name; mark();
  next = name === 'desk' ? `/?t=${encodeURIComponent(token)}` : PAGES[name];
  frame.src = 'about:blank';           // leave first: the old screen's live connections can block the next one
}
frame.addEventListener('load', () => {             // a screen can move on by itself (its own buttons)
  if (next) { const url = next; next = ''; frame.src = url; return; }
  try {
    const doc = frame.contentDocument, last = frame.contentWindow.location.pathname.split('/').pop().replace('.html', '');
    screen = !last || last === 'index' ? 'desk' : last; mark(); report();
    if (screen === 'home') {                       // the controller already has these; showing them twice is noise
      const css = doc.createElement('style');
      css.textContent = '#cmd, #narration, .hbtns a { display: none !important; }';
      doc.head.appendChild(css);
    }
  } catch (e) { /* another site in the frame */ }
});

/* ---------- the voice engine ---------- */
const subs = new Map();
const on = (kind, fn) => { if (!subs.has(kind)) subs.set(kind, []); subs.get(kind).push(fn); };
let settings = {};
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const fastKind = (raw) => (/^(?:alex[,\s]+)?(?:stop|wait|hold on|be quiet|stop talking)[.!]?$/i.test(String(raw || '').trim()) ? { k: 'stop' } : null);
const hush = () => { alex.hush(); post('/api/alex/hush', {}); };

async function say(text, extra = { voice: true }) {
  text = String(text || '').trim(); if (!text) return;
  line('you', text);
  try {
    const r = await api('/api/alex/say', { method: 'POST', body: { text, ...extra } });
    if (r.text && !['brain', 'opened', 'focused'].includes(r.kind) && !(r.kind === 'asleep' && extra.voice) && r.text.toLowerCase() !== text.toLowerCase()) line('alex', r.text);
  } catch (e) { line('alex', `I could not do that: ${e.message}`); }
  poll();
}
const alex = voice.mount($('voice'), {
  api, on, esc, token: () => token, say: (text, extra) => say(text, { voice: true, ...extra }), fastKind,
  fastRun: (d, text) => { alex.hush(); say(text); },
  toast: (t) => line('alex', t), settings: () => settings, exec: () => {},
  saveSettings: async (patch) => { Object.assign(settings, patch); await api('/api/alex/settings', { method: 'POST', body: patch }); },
  event: (kind, data) => post('/api/alex/event', { kind, source: 'home', data }),
  greetLine: () => 'Say “Alex, wake up” or clap three times to wake me.',
});
alex.orb.start = () => {}; alex.orb.stop();        // the big ball is gone: never draw it
function line(who, text) { if (String(text || '').trim()) alex.line(who, String(text)); }
const loadSettings = async () => {
  try { const s = await api('/api/alex/settings'); const changed = !!s.muted !== !!settings.muted || !('muted' in settings); settings = s; if (changed) alex.settings(s); } catch (e) { /* keep the last */ }
};

/* ---------- what ALEX is doing ---------- */
let awake = false;
const root = $('voice').querySelector('.alex');
const LABEL = { Idle: ['idle', 'Ready'], 'Needs you': ['waiting', 'Needs you'], Listening: ['listening', 'Listening…'], Thinking: ['thinking', 'Working on it…'], Speaking: ['speaking', 'Speaking…'], Muted: ['muted', 'Microphone off'] };
function paint() {
  const [s, text] = LABEL[root.querySelector('.st b').textContent] || LABEL.Idle;
  const asleep = !awake && (s === 'idle' || s === 'waiting');
  dock.dataset.s = asleep ? 'asleep' : s;
  $('state').textContent = asleep ? 'Asleep · “Alex, wake up” or 3 claps' : s === 'idle' && awake && !settings.muted ? 'Awake · listening to everything' : text;
  $('wake').hidden = awake; $('sleep').hidden = !awake;
  $('mute').textContent = settings.muted ? 'Unmute mic' : 'Mute mic';
}
new MutationObserver(paint).observe(root.querySelector('.st'), { subtree: true, childList: true, characterData: true });
const poll = async () => { try { awake = !!(await api('/api/alex/home_open')).awake; paint(); } catch (e) { $('state').textContent = 'Face is not answering'; } };

/* ---------- one live stream; it also tells Face that ALEX's window is open and listening ---------- */
on('ui_command', (ev) => { const d = ev.data || {}; if (d.action === 'goto') show(d.target); else if (d.action === 'mute' && !settings.muted) { alex.toggleMute(); paint(); } });
on('narration', (ev) => { const d = ev.data || {}; alex.caption(d.stopped || !d.text ? null : d); });
on('alex_state', () => poll());
on('greeting', () => poll());
const cid = Math.random().toString(36).slice(2, 12).padEnd(8, '0');
const stream = new EventSource(`/api/stream?t=${encodeURIComponent(token)}&page=home&cid=${cid}`);
['ui_command', 'alex_state', 'transcript', 'reply', 'speak', 'speak_stop', 'job', 'greeting', 'clap', 'swarm', 'narration'].forEach((kind) =>
  stream.addEventListener(kind, (e) => {
    let ev; try { ev = JSON.parse(e.data); } catch (err) { return; }
    for (const fn of subs.get(kind) || []) { try { fn(ev); } catch (err) { console.error(kind, err); } }
  }));
stream.addEventListener('open', report);           // after a Face restart it must learn the screen again
addEventListener('pagehide', () => navigator.sendBeacon(`/api/alex/home_bye?t=${encodeURIComponent(token)}&cid=${cid}`));

/* ---------- buttons and typing ---------- */
$('ask').addEventListener('submit', (e) => { e.preventDefault(); const t = $('text').value.trim(); $('text').value = ''; if (t) say(t, { order: true }); });
$('hush').addEventListener('click', hush);
$('mute').addEventListener('click', () => { alex.toggleMute(); paint(); });
dock.addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.screen) show(b.dataset.screen);
  if (b.dataset.say) say(b.dataset.say, { order: true });
});

/* ---------- always on top, never lost: movable, shrinkable, kept inside the window ---------- */
const store = (k, v) => { try { if (v === undefined) return JSON.parse(localStorage.getItem(k)); localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* storage blocked */ } return null; };
function place(x, y) {
  const r = dock.getBoundingClientRect();
  Object.assign(dock.style, { left: `${Math.max(4, Math.min(x, innerWidth - r.width - 4))}px`, top: `${Math.max(4, Math.min(y, innerHeight - r.height - 4))}px`, right: 'auto', bottom: 'auto' });
}
const keep = () => { const p = store('alex.dock'); if (p) place(p.x, p.y); };
function setSmall(small) { dock.classList.toggle('small', small); $('size').textContent = small ? '+' : '–'; store('alex.dock.small', small); keep(); }
$('size').addEventListener('click', () => setSmall(!dock.classList.contains('small')));
$('head').addEventListener('pointerdown', (e) => {
  if (e.target.closest('button')) return;
  const r = dock.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
  const move = (ev) => place(ev.clientX - dx, ev.clientY - dy);
  const up = () => { frame.style.pointerEvents = ''; removeEventListener('pointermove', move); removeEventListener('pointerup', up); const q = dock.getBoundingClientRect(); store('alex.dock', { x: q.left, y: q.top }); };
  frame.style.pointerEvents = 'none';              // or the frame swallows the drag
  addEventListener('pointermove', move); addEventListener('pointerup', up);
});
addEventListener('resize', keep);
new ResizeObserver(keep).observe(dock);

setSmall(!!store('alex.dock.small'));
loadSettings().then(paint); poll(); setInterval(poll, 3000); setInterval(loadSettings, 6000);
show('home');
