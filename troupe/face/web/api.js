// troupe face — transport: token, fetch wrapper, SSE stream with backoff + offline banner, and the ?demo=1
// backend that replays demo-events.json through the very same api() / event paths (no server needed).
import { FlowFold } from './flow.js';

const qs = new URLSearchParams(location.search);
export const DEMO = qs.get('demo') === '1';
export const KINDS = ['order', 'ledger_item', 'ledger_update', 'worker_start', 'activity', 'tool', 'worker_end', 'question',
  'answer', 'approval_request', 'approval_result', 'decision', 'message', 'rating', 'morale', 'repo_change', 'session_update',
  'chat_delta', 'chat_message', 'turn_end', 'error', 'alert', 'roster_change'];

let token = qs.get('t') || '';
try {
  if (token) sessionStorage.setItem('troupe.token', token);
  token = sessionStorage.getItem('troupe.token') || token;
} catch (e) { /* storage blocked: keep the query token in memory */ }
if (qs.has('t')) { // keep the token out of the address bar / history once stored
  qs.delete('t'); try { history.replaceState(null, '', location.pathname + (qs.toString() ? '?' + qs : '') + location.hash); } catch (e) { /* file:// */ }
}
export const getToken = () => token;

/* ---------- tiny event bus ---------- */
const subs = new Map();
export function on(kind, fn) { if (!subs.has(kind)) subs.set(kind, new Set()); subs.get(kind).add(fn); return () => subs.get(kind).delete(fn); }
let lastId = 0;
function dispatch(ev) {
  if (!ev || typeof ev !== 'object') return;
  if (typeof ev.id === 'number') { if (ev.id <= lastId) return; lastId = ev.id; }
  for (const k of [ev.kind, '*']) for (const fn of subs.get(k) || []) { try { fn(ev); } catch (e) { console.error('handler', k, e); } }
}

/* ---------- banner ---------- */
function banner(text, ok) {
  const b = document.getElementById('banner'); if (!b) return;
  if (!text) { b.hidden = true; return; }
  b.textContent = text; b.classList.toggle('ok', !!ok); b.hidden = false;
}

/* ---------- fetch ---------- */
export async function api(path, { method = 'GET', body } = {}) {
  if (DEMO) return demo.handle(path, method, body);
  const res = await fetch(path, {
    method, cache: 'no-store',
    headers: { 'X-Troupe-Token': token, ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data = text; try { data = text ? JSON.parse(text) : null; } catch (e) { /* plain text */ }
  if (!res.ok) throw new Error((data && data.error) || `${res.status} ${res.statusText}`);
  return data;
}

/* ---------- SSE ---------- */
let es = null, backoff = 1000, retryT = null, wasDown = false;
export function connect() {
  if (DEMO) { demo.start(); return; }
  clearTimeout(retryT);
  if (es) es.close();
  es = new EventSource(`/api/stream?t=${encodeURIComponent(token)}&since=${lastId}`);
  const h = (e) => { try { dispatch(JSON.parse(e.data)); } catch (err) { /* bad frame */ } };
  KINDS.forEach((k) => es.addEventListener(k, h));
  es.onmessage = h;
  es.onopen = () => {
    backoff = 1000;
    if (wasDown) { banner('Back online', true); setTimeout(() => banner(''), 1800); wasDown = false; dispatch({ kind: 'face_reconnect' }); }
  };
  es.onerror = () => {
    es.close(); es = null; wasDown = true;
    banner(navigator.onLine === false ? 'Offline — reconnecting…' : `Live updates interrupted — retrying in ${Math.round(backoff / 1000)}s…`);
    retryT = setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 30000);
  };
}
addEventListener('online', () => { if (!DEMO && !es) connect(); });
addEventListener('visibilitychange', () => {
  if (!document.hidden && !DEMO && (!es || es.readyState === EventSource.CLOSED)) connect();
});


/* ---------- demo backend (?demo=1) ---------- */
const demo = {
  data: null, fold: null, played: [], seq: 0, started: false, court: null,
  async load() {
    if (this.data) return this.data;
    const res = await fetch(new URL('demo-events.json', import.meta.url)); this.data = await res.json();
    const tf = this.data.state.court.task_forces || {};
    this.fold = new FlowFold((name) => Object.keys(tf).find((k) => tf[k].some((w) => w === name || w.replace(/_\d+$/, '') === name.replace(/_\d+$/, ''))) || '');
    return this.data;
  },
  emit(ev) {
    ev = { source: 'claude', data: {}, ...ev, id: ++this.seq, ts: ev.ts || new Date().toISOString() };
    delete ev.at; this.fold.fold(ev); this.played.push(ev);
    const s = this.data.state.sessions.find((x) => x.id === ev.session);
    if (s) { if (ev.kind === 'question' || ev.kind === 'approval_request') s.state = 'waiting'; else if (ev.kind === 'turn_end') s.state = 'idle'; else if (['order', 'chat_delta', 'worker_start'].includes(ev.kind)) s.state = 'working'; s.spend += Number(ev.data.tokens) || 0; }
    dispatch(ev);
  },
  async start() {
    if (this.started) return; this.started = true;
    const d = await this.load();
    banner('Demo mode — synthetic events, no server', true); setTimeout(() => banner(''), 2600);
    for (const ev of d.events) setTimeout(() => this.emit(JSON.parse(JSON.stringify(ev))), ev.at || 0);
    for (const ev of d.auto || []) {
      setTimeout(() => {
        const id = ev.data && ev.data.id;
        if (id && this.played.some((p) => (p.kind === 'approval_result' || p.kind === 'answer') && p.data.id === id)) return;
        this.emit(JSON.parse(JSON.stringify(ev)));
      }, ev.at || 0);
    }
  },
  reply(session, text) {
    const sid = session; const chat_id = this.data.chat_id;
    this.emit({ session: sid, kind: 'order', summary: text, data: { prompt: text, chat_id } });
    const words = `Demo reply: I heard **“${text.slice(0, 80)}”**. In a live session this goes to your own Claude or Codex CLI.`.split(/(?<= )/);
    words.forEach((w, i) => setTimeout(() => this.emit({ session: sid, kind: 'chat_delta', data: { text: w, part: 'text', chat_id } }), 120 + i * 45));
    setTimeout(() => this.emit({ session: sid, kind: 'turn_end', summary: 'Turn finished', data: { chat_id, tokens: 420, duration_ms: 1300 } }), 200 + words.length * 45);
  },
  async handle(path, method, body) {
    const d = await this.load();
    const u = new URL(path, location.href); const p = u.pathname; const sid = d.chat_session;
    await new Promise((r) => setTimeout(r, 40));
    if (p === '/api/state') return { ...d.state, flows: this.fold.list(), chats: [{ chat_id: d.chat_id, ai: 'claude', session: sid }] };
    if (p === '/api/sessions') { const q = (u.searchParams.get('q') || '').toLowerCase(); return d.state.sessions.filter((s) => !q || (s.title + ' ' + s.repo + ' ' + s.cwd).toLowerCase().includes(q)); }
    let m;
    if ((m = p.match(/^\/api\/sessions\/(\w+)\/([^/]+)\/action$/))) {
      if (body.action === 'export') return { markdown: `# ${m[2]}\n\n(demo export)\n` };
      if (body.action === 'fork') return { chat_id: d.chat_id };
      if (body.action === 'rename') { const s = d.state.sessions.find((x) => x.id === decodeURIComponent(m[2])); if (s) s.title = body.value; }
      return { ok: true };
    }
    if ((m = p.match(/^\/api\/sessions\/(\w+)\/([^/]+)$/))) return d.transcripts[decodeURIComponent(m[2])] || { meta: {}, messages: [{ role: 'assistant', text: '_No transcript in the demo for this one._' }] };
    if (p === '/api/flows') return this.fold.list(u.searchParams.get('session') || null);
    if ((m = p.match(/^\/api\/flows\/(.+)$/))) return this.fold.get(decodeURIComponent(m[1]));
    if (p === '/api/history') return this.played.map((e) => ({ ...e, flow: undefined }));
    if (p === '/api/chat' && method === 'POST') return { chat_id: d.chat_id, session: sid };
    if ((m = p.match(/^\/api\/chat\/([^/]+)\/(\w+)$/))) {
      if (m[2] === 'commands') return d.commands;
      if (m[2] === 'send') { setTimeout(() => this.emit({ session: sid, kind: 'chat_message', summary: body.text, data: { role: 'user', text: body.text, chat_id: d.chat_id } }), 30); this.reply(sid, body.text); return { ok: true }; }
      if (m[2] === 'interrupt') { this.emit({ session: sid, kind: 'turn_end', summary: 'Interrupted', data: { chat_id: d.chat_id, error: 'interrupted' } }); return { ok: true }; }
      return { ok: true };
    }
    if (p === '/api/files') { const q = (u.searchParams.get('q') || '').toLowerCase(); return d.files.filter((f) => f.toLowerCase().includes(q)).slice(0, 50); }
    if ((m = p.match(/^\/api\/approvals\/(.+)$/))) { this.emit({ session: sid, kind: 'approval_result', summary: `${body.decision}: Bash`, data: { ...body, id: decodeURIComponent(m[1]), chat_id: d.chat_id } }); return { ok: true }; }
    if ((m = p.match(/^\/api\/questions\/(.+)$/))) { this.emit({ session: sid, kind: 'answer', summary: 'answered', data: { ...body, id: decodeURIComponent(m[1]), chat_id: d.chat_id } }); return { ok: true }; }
    if (p === '/api/bus') { this.emit({ session: sid, kind: 'message', summary: body.body, worker: { name: body.sender }, data: { sender: body.sender, to: body.to } }); return { ok: true }; }
    if (p === '/api/settings') return {};
    throw new Error('not in demo');
  },
};
