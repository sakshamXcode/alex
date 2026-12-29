// troupe face — flow board: deterministic layout from node level/lane, HTML cards, SVG edges,
// Web Animations API motion, zoom / fit / follow-live, session filter, history replay, worker side sheet.
import { esc, md } from './chat.js';

const SPRING = 'cubic-bezier(.34,1.56,.64,1)';
const R_ID = /\bR\d+\b/g;
const VERDICT_RE = /\b(PASS|FAIL|ACCEPT|REJECT)\b/;
const GOOD = new Set(['PASS', 'ACCEPT', 'ALLOW', 'ALLOW_SESSION']);
const GROUP_WINDOW = 1.5;
export const FLOW_KINDS = new Set(['ledger_item', 'ledger_update', 'worker_start', 'activity', 'tool', 'worker_end',
  'question', 'answer', 'approval_request', 'approval_result', 'decision', 'turn_end']);

const tsec = (v) => { const t = Date.parse(v); return Number.isNaN(t) ? Date.now() / 1000 : t / 1000; };
const clip = (t, n = 200) => { t = String(t ?? '').split(/\s+/).join(' ').trim(); return t.length <= n ? t : t.slice(0, n - 1) + '…'; };
const reduced = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

function ledgerState(items) {
  if (!items || !items.length) return 'queued';
  const s = new Set(items.map((i) => i.state));
  if (s.size === 1 && s.has('done')) return 'done';
  if (s.has('waiting')) return 'waiting';
  return s.has('done') ? 'working' : 'queued';
}

/* ------------------------------------------------------------------------------------------------
 * FlowFold — a JS port of troupe/face/flows.py. The live server folds on its side; the browser uses
 * this for demo mode and for history replay, so both draw exactly what the server would draw.
 * ---------------------------------------------------------------------------------------------- */
export class FlowFold {
  constructor(taskForceOf = () => '') {
    this.flows = new Map(); this.cur = {}; this.alias = new Map(); this.n = 0; this.tf = taskForceOf;
  }
  seq() { return ++this.n; }
  newFlow(sid, ts, title, prompt = '', synthetic = false, orderId = '') {
    let fid = `f-${(sid || 'x').slice(0, 8)}-${(orderId || String(this.seq())).slice(0, 8)}`;
    while (this.flows.has(fid)) fid += 'x';
    const f = { id: fid, session: sid, title: clip(title, 80), prompt: clip(prompt, 2000), started: ts, ended: null,
      tokens: 0, repo: [], ledger: null, stages: [], nodes: {}, end: null, synthetic, pkey: prompt.slice(0, 300),
      now: '', t0: tsec(ts) };
    this.flows.set(fid, f); this.cur[sid] = fid;
    return f;
  }
  flowFor(ev) {
    if (ev.flow && this.flows.has(ev.flow)) return this.flows.get(ev.flow);
    return this.flows.get(this.cur[ev.session]) || this.newFlow(ev.session, ev.ts, '(session activity)', '', true);
  }
  find(tu, ag) {
    for (const key of [tu ? 'tu:' + tu : '', ag ? 'ag:' + ag : '']) {
      if (key && this.alias.has(key)) {
        const [fid, nid] = this.alias.get(key); const f = this.flows.get(fid);
        if (f && f.nodes[nid]) return [f, f.nodes[nid]];
      }
    }
    return [null, null];
  }
  bind(f, node) {
    if (node.tool_use_id) this.alias.set('tu:' + node.tool_use_id, [f.id, node.id]);
    if (node.agent_id) this.alias.set('ag:' + node.agent_id, [f.id, node.id]);
  }
  stage(f, kind, turn, ts) {
    const t = tsec(ts); const last = f.stages[f.stages.length - 1];
    if (kind === 'workers' && last && last.kind === 'workers'
        && ((turn && last.turn === turn) || (!turn && !last.turn && Math.abs(t - last.t) <= GROUP_WINDOW))) return last;
    const st = { kind, turn, t, nodes: [] }; f.stages.push(st); return st;
  }
  add(f, st, node) { f.nodes[node.id] = node; st.nodes.push(node.id); return node; }

  fold(ev) {
    const kind = ev.kind; const data = ev.data || {};
    if (kind === 'order') return this.order(ev, data);
    if (kind === 'rating' || kind === 'morale') return this.decorate(ev, data);
    if (kind === 'repo_change') return this.repoChange(ev, data);
    if (!FLOW_KINDS.has(kind) || !ev.session) return;
    const f = this.flowFor(ev); ev.flow = f.id;
    if (kind === 'worker_start') this.worker(f, ev, data);
    else if (kind === 'worker_end') this.workerEnd(f, ev, data);
    else if (kind === 'activity' || kind === 'tool') this.activity(f, ev, data, kind);
    else if (kind === 'question' || kind === 'approval_request') this.question(f, ev, data, kind);
    else if (kind === 'answer' || kind === 'approval_result') this.answer(f, ev, data, kind);
    else if (kind === 'decision') this.decision(f, ev, data);
    else if (kind === 'ledger_update') { const items = data.items || []; f.ledger = { items, state: ledgerState(items) }; }
    else if (kind === 'turn_end') {
      f.ended = ev.ts;
      f.end = { state: data.error ? 'failed' : 'done', ended: ev.ts, tokens: data.tokens || 0, text: clip(data.text || ev.summary, 400) };
      f.tokens += Number(data.tokens) || 0;
    }
  }
  order(ev, data) {
    const sid = ev.session || ''; const prompt = data.prompt || ev.summary || '';
    const cur = this.flows.get(this.cur[sid]);
    if (cur && cur.pkey === prompt.slice(0, 300) && Math.abs(tsec(ev.ts) - cur.t0) < 60) { ev.flow = cur.id; return; }
    if (cur && cur.synthetic && !cur.stages.length && !cur.ledger) {
      Object.assign(cur, { title: clip(prompt, 80), prompt: clip(prompt, 2000), synthetic: false, pkey: prompt.slice(0, 300), started: ev.ts, t0: tsec(ev.ts) });
      ev.flow = cur.id; return;
    }
    const f = this.newFlow(sid, ev.ts, prompt, prompt, false, String(data.order_id || ''));
    ev.flow = f.id; ev.node = 'start';
  }
  worker(f, ev, data) {
    const tu = data.tool_use_id, ag = data.agent_id; const wk = ev.worker || {};
    const wtype = wk.type || data.agent_type || wk.name || 'worker';
    let [f2, node] = this.find(tu, ag);
    if (!node) {
      for (const c of Object.values(f.nodes)) {
        if (c.kind === 'worker' && c.state === 'working' && c.worker.type === wtype
            && ((tu && !c.tool_use_id) || (ag && !c.agent_id)) && Math.abs(tsec(ev.ts) - tsec(c.started)) < 60) { node = c; f2 = f; break; }
      }
    }
    if (node) {
      for (const k of ['tool_use_id', 'agent_id']) if (data[k] && !node[k]) node[k] = data[k];
      if (data.description && !node.sub) node.sub = clip(data.description, 200);
      this.bind(f2, node); ev.node = node.id; ev.flow = f2.id; return;
    }
    const text = ['description', 'prompt'].map((k) => data[k] || '').join(' ');
    const nid = 'w:' + String(tu || ag || this.seq()).slice(0, 32);
    const st = this.stage(f, 'workers', data.turn, ev.ts);
    const name = wk.name || wtype; const model = wk.model || data.model || '';
    node = { id: nid, kind: 'worker', label: name, sub: clip(data.description || '', 200), state: 'working',
      worker: { name, type: wtype, model }, model, ledger_ids: [...new Set(text.match(R_ID) || [])].sort(),
      now: '', tools: 0, tokens: 0, started: ev.ts, ended: null, tool_use_id: tu || '', agent_id: ag || '',
      report: '', group: this.tf(name), source: ev.source };
    this.add(f, st, node); this.bind(f, node); ev.node = nid;
  }
  workerEnd(f, ev, data) {
    let [f2, node] = this.find(data.tool_use_id, data.agent_id);
    if (!node) { this.worker(f, ev, data); [f2, node] = this.find(data.tool_use_id, data.agent_id); }
    if (!node) return;
    Object.assign(node, { state: data.error || data.is_error ? 'failed' : 'done', ended: ev.ts, now: '', report: clip(data.text || ev.summary, 2000) });
    ev.node = node.id; ev.flow = f2.id;
  }
  activity(f, ev, data, kind) {
    const [, node] = this.find(data.worker_tool_use_id, data.agent_id);
    const tokens = Number(data.tokens) || 0;
    if (!node) { f.tokens += tokens; if (ev.summary) f.now = ev.summary; return; }
    if (node.state === 'queued') node.state = 'working';
    if (kind === 'tool') node.tools += 1;
    node.tokens += tokens;
    if (node.state === 'working' && ev.summary) node.now = ev.summary;
    ev.node = node.id;
  }
  question(f, ev, data, kind) {
    const rid = String(data.id || ''); const nid = 'q:' + (rid || this.seq());
    if (f.nodes[nid]) return;
    const st = this.stage(f, 'q', null, ev.ts);
    this.add(f, st, { id: nid, kind: 'question', label: kind === 'approval_request' ? 'approval' : 'question',
      sub: clip(ev.summary, 200), state: 'waiting', started: ev.ts, ended: null, request_id: rid });
    if (rid) this.alias.set('rq:' + rid, [f.id, nid]);
    ev.node = nid;
  }
  answer(f, ev, data, kind) {
    const rid = String(data.id || ''); let node = null;
    if (rid && this.alias.has('rq:' + rid)) { const [fid, nid] = this.alias.get('rq:' + rid); node = (this.flows.get(fid) || f).nodes[nid]; }
    if (!node) { const w = Object.values(f.nodes).filter((n) => n.kind === 'question' && n.state === 'waiting'); node = w[w.length - 1] || null; }
    const decision = String(data.decision || '').toLowerCase(); const denied = decision === 'deny';
    if (node) { node.state = denied ? 'failed' : 'done'; node.ended = ev.ts; ev.node = node.id; }
    if (kind === 'approval_result' && decision) {
      const st = this.stage(f, 'd', null, ev.ts);
      this.add(f, st, { id: 'd:' + this.seq(), kind: 'decision', label: decision, sub: clip(ev.summary, 200),
        state: denied ? 'failed' : 'done', started: ev.ts, ended: ev.ts });
    }
  }
  decision(f, ev, data) {
    const verdict = String(data.verdict || '').toUpperCase();
    const key = 'dec:' + String(data.tool_use_id || data.agent_id || '');
    if (key.length > 4 && this.alias.has(key)) return;
    const st = this.stage(f, 'd', null, ev.ts); const nid = 'd:' + this.seq();
    this.add(f, st, { id: nid, kind: 'decision', label: verdict || 'decision', sub: clip(ev.summary, 200),
      state: verdict && !GOOD.has(verdict) ? 'failed' : 'done', worker: ev.worker, started: ev.ts, ended: ev.ts });
    if (key.length > 4) this.alias.set(key, [f.id, nid]);
    ev.node = nid;
  }
  repoChange(ev, data) {
    const live = [...this.flows.values()].slice(-20).filter((f) => !f.ended);
    for (const f of live) {
      f.repo.push({ ts: ev.ts, repo: data.repo || '', branch: data.branch || '', change: data.change || '', summary: ev.summary || '' });
      f.repo.splice(0, Math.max(0, f.repo.length - 20));
    }
    if (live.length) ev.flow = live[live.length - 1].id;
  }
  decorate(ev, data) {
    const name = data.worker || (ev.worker || {}).name || ''; if (!name) return;
    const base = name.replace(/_\d+$/, '');
    for (const f of [...this.flows.values()].slice(-50).reverse()) {
      for (const node of Object.values(f.nodes)) {
        const wk = node.worker || {};
        if (node.kind === 'worker' && (wk.name === name || wk.type === name || (wk.name || '').replace(/_\d+$/, '') === base)) {
          const o = {}; for (const k of ['score', 'gold', 'lashes', 'emotion', 'lesson']) if (k in data) o[k] = data[k];
          node[ev.kind] = o; ev.flow = f.id; ev.node = node.id; return;
        }
      }
    }
  }
  graph(f) {
    const nodes = [{ id: 'start', kind: 'start', label: f.title, sub: 'your order', state: 'done', level: 0, lane: 0, started: f.started }];
    const edges = []; let prev = ['start'], level = 1;
    const ek = (p) => { const k = (f.nodes[p] || {}).kind; return k === 'decision' ? 'verdict' : k === 'question' ? 'answer' : 'flow'; };
    if (f.ledger) {
      const items = f.ledger.items; const done = items.filter((i) => i.state === 'done').length;
      nodes.push({ id: 'ledger', kind: 'ledger', label: 'ledger', sub: `${done}/${items.length} done`, state: f.ledger.state,
        ledger_ids: items.map((i) => i.id), items, level: 1, lane: 0 });
      edges.push({ from: 'start', to: 'ledger', kind: 'flow' }); prev = ['ledger']; level = 2;
    }
    for (const st of f.stages) {
      const ids = [...st.nodes].sort((a, b) => ((f.nodes[a].group || '~').localeCompare(f.nodes[b].group || '~')) || st.nodes.indexOf(a) - st.nodes.indexOf(b));
      ids.forEach((nid, lane) => {
        nodes.push({ ...f.nodes[nid], level, lane });
        for (const p of prev) edges.push({ from: p, to: nid, kind: ek(p) });
      });
      prev = ids; level += 1;
    }
    const end = f.end || {};
    nodes.push({ id: 'end', kind: 'end', label: 'report to you', sub: end.text || '', state: end.state || 'queued', level, lane: 0, ended: f.ended, tokens: end.tokens || 0 });
    for (const p of prev) edges.push({ from: p, to: 'end', kind: ek(p) });
    const tokens = f.tokens + Object.values(f.nodes).reduce((a, n) => a + (n.kind === 'worker' ? n.tokens || 0 : 0), 0);
    return { id: f.id, session: f.session, title: f.title, started: f.started, ended: f.ended, tokens, repo: f.repo, now: f.now, nodes, edges };
  }
  list(session = null, limit = 50) {
    return [...this.flows.values()].filter((f) => !session || f.session === session).slice(-limit).map((f) => this.graph(f));
  }
  get(id) { const f = this.flows.get(id); return f ? this.graph(f) : null; }
}

/* ------------------------------------------------------------------------------------------------ */
const SIZE = { start: [230, 54], end: [230, 54], worker: [250, 168], question: [124, 124], decision: [124, 124] };
const COL_GAP = 80, ROW_GAP = 40, PAD = 60;
const MIN_K = 0.8, MAX_K = 2.2; // cards stay readable: never below 0.8 — long flows scroll instead of shrinking

function nodeSize(n) {
  if (n.kind === 'ledger') return [256, 46 + Math.max(1, (n.items || []).length) * 26];
  return SIZE[n.kind] || SIZE.worker;
}

export function workerIcon(n) {
  const s = `${(n.worker || {}).type || ''} ${n.label || ''}`.toLowerCase();
  if (n.source === 'codex' || s.includes('codex')) return '✦';
  if (/scout|jasoos|khoji|explore|search/.test(s)) return '🔍';
  if (/mistri|build|karigar/.test(s)) return '🔨';
  if (/nyay|judge|verdict/.test(s)) return '⚖';
  if (/pariksh|challeng|skeptic|test/.test(s)) return '🧪';
  if (/sahayak|helper/.test(s)) return '🧩';
  if (/munshi|scribe|shabda|sutra|plan/.test(s)) return '📜';
  if (/senapati|muster/.test(s)) return '🛡';
  if (/khazanchi|treasur/.test(s)) return '💰';
  return '🤖';
}
const tierOf = (m) => { m = String(m || '').toLowerCase(); return m.includes('opus') ? 'opus' : m.includes('haiku') ? 'haiku' : m ? 'sonnet' : ''; };
export function fmtTok(n) { n = Number(n) || 0; return n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'k' : String(n); }
export function fmtDur(s) { s = Math.max(0, Math.round(s)); return s < 60 ? s + 's' : s < 3600 ? Math.floor(s / 60) + 'm ' + (s % 60) + 's' : Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm'; }
const elapsed = (n) => (n.started ? fmtDur(((n.ended ? tsec(n.ended) : Date.now() / 1000)) - tsec(n.started)) : '');

function nodeHTML(n) {
  if (n.kind === 'start' || n.kind === 'end') {
    const meta = n.kind === 'end' && n.state === 'done' ? `<small>${fmtTok(n.tokens)} tok</small>` : '';
    return `<span class="pdot"></span><span class="plabel">${n.kind === 'start' ? 'START · ' : 'END · '}${esc(n.label)}</span>${meta}`;
  }
  if (n.kind === 'ledger') {
    const items = n.items || [];
    const li = items.map((i) => {
      const s = i.state === 'done' ? 'done' : i.state === 'waiting' ? 'waiting' : i.state === 'progress' ? 'progress' : 'open';
      const mark = s === 'done' ? '✓' : s === 'waiting' ? '!' : s === 'progress' ? '•' : '';
      return `<li title="${esc(i.evidence || i.text || '')}"><span class="tick" data-s="${s}" data-id="${esc(i.id)}">${mark}</span><b>${esc(i.id)}</b><span>${esc(i.text || '')}</span></li>`;
    }).join('');
    return `<h4><span>▤ Ledger</span><span>${esc(n.sub || '')}</span></h4><ul>${li || '<li>no items yet</li>'}</ul>`;
  }
  if (n.kind === 'question' || n.kind === 'decision') {
    return `<div class="diamond"></div><div class="d-label">${esc(n.kind === 'question' ? (n.label === 'approval' ? '🔐 approval' : '? question') : n.label)}</div><div class="d-cap">${esc(n.sub || '')}</div>`;
  }
  const t = tierOf(n.model);
  const ids = (n.ledger_ids || []).map((i) => `<span class="chip">${esc(i)}</span>`).join('');
  const rate = n.rating && n.rating.score != null ? `<span class="badge-rate" title="${esc(n.rating.lesson || 'rating')}">${esc(n.rating.score)}</span>` : '';
  const mo = n.morale ? [n.morale.emotion, n.morale.gold != null ? `🪙${n.morale.gold}` : '', n.morale.lashes ? `⚡${n.morale.lashes}` : ''].filter(Boolean).join(' · ') : '';
  const type = (n.worker || {}).type && (n.worker || {}).type !== n.label ? (n.worker || {}).type : (n.state || '');
  return `<div class="nw-top"><span class="nw-ico">${workerIcon(n)}</span><div style="min-width:0"><div class="nw-name">${esc(n.label)}</div><div class="nw-type">${esc(type)}</div></div></div>
<div class="nw-task">${esc(n.sub || '—')}</div>
<div class="nw-now">${esc(n.now || (n.state === 'done' ? 'handed back' : n.state === 'failed' ? 'failed' : 'starting…'))}</div>
<div class="nw-foot">${t ? `<span class="chip tier t-${t}">${esc(n.model)}</span>` : ''}${ids}<span>🔧${n.tools || 0}</span><span class="nw-el">${elapsed(n)}</span><span>${fmtTok(n.tokens)}</span></div>${rate}${mo ? `<span class="badge-morale">${esc(mo)}</span>` : ''}`;
}

function sig(n) {
  return JSON.stringify([n.label, n.sub, n.state, n.now, n.tools, n.tokens, n.items, n.rating, n.morale, n.model, n.ledger_ids, n.ended]);
}

export class Board {
  constructor({ api, sessionTitle = (s) => s, onWorkers = () => {} }) {
    this.api = api; this.sessionTitle = sessionTitle; this.onWorkers = onWorkers;
    const $ = (id) => document.getElementById(id);
    this.el = { board: $('board'), world: $('board-world'), edges: $('edges'), empty: $('board-empty'), sess: $('flow-session'),
      pick: $('flow-pick'), follow: $('z-follow'), hist: $('z-history'), scrub: $('scrubber'), date: $('hist-date'),
      play: $('hist-play'), range: $('hist-range'), pos: $('hist-pos'), repo: $('repo-strip'), sheet: $('sheet'),
      mini: $('minimap'), miniWin: $('minimap-win') };
    this.graphs = new Map(); this.sel = null; this.follow = true; this.view = { x: 0, y: 0, k: 1 };
    this.nodeEls = new Map(); this.edgeEls = new Map(); this.groupEls = new Map(); this.pos = new Map();
    this.fetching = new Map(); this.replay = null; this.paused = [];
    this.bindUI();
    setInterval(() => this.tick(), 1000);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) { this.paused = document.getAnimations().filter((a) => a.playState === 'running'); this.paused.forEach((a) => a.pause()); }
      else { this.paused.forEach((a) => a.play()); this.paused = []; }
    });
  }

  /* ---------- data ---------- */
  setFlows(list) {
    for (const g of list || []) this.graphs.set(g.id, g);
    this.refreshPickers();
    if (!this.sel || !this.graphs.has(this.sel)) this.sel = this.newest();
    this.render(true);
  }
  newest() {
    const sess = this.el.sess.value; let best = null;
    for (const g of this.graphs.values()) if (!sess || g.session === sess) if (!best || String(g.started) >= String(best.started)) best = g;
    return best ? best.id : null;
  }
  handle(ev) {
    if (!ev.flow) return;
    if (!(FLOW_KINDS.has(ev.kind) || ['order', 'rating', 'morale', 'repo_change'].includes(ev.kind))) return;
    this.fetchFlow(ev.flow);
  }
  fetchFlow(id) {
    if (this.fetching.has(id)) { this.fetching.get(id).again = true; return; }
    const job = { again: false }; this.fetching.set(id, job);
    setTimeout(async () => {
      try {
        const g = await this.api(`/api/flows/${encodeURIComponent(id)}`);
        if (g && g.id) {
          const isNew = !this.graphs.has(g.id); this.graphs.set(g.id, g);
          if (isNew) this.refreshPickers();
          const sess = this.el.sess.value;
          if (this.follow && !this.replay && (!sess || g.session === sess)) this.sel = g.id;
          if (this.sel === g.id && !this.replay) { this.el.pick.value = g.id; this.render(); }
          this.reportWorkers();
        }
      } catch (e) { /* keep the last graph; the next event retries */ }
      this.fetching.delete(id);
      if (job.again) this.fetchFlow(id);
    }, 90);
  }
  reportWorkers() {
    let n = 0; for (const g of this.graphs.values()) for (const x of g.nodes) if (x.kind === 'worker' && x.state === 'working') n++;
    this.onWorkers(n);
  }
  refreshPickers() {
    const sessions = [...new Set([...this.graphs.values()].map((g) => g.session).filter(Boolean))];
    const sv = this.el.sess.value;
    this.el.sess.innerHTML = '<option value="">All sessions</option>' + sessions.map((s) => `<option value="${esc(s)}">${esc(clip(this.sessionTitle(s), 40))}</option>`).join('');
    this.el.sess.value = sessions.includes(sv) ? sv : '';
    const list = [...this.graphs.values()].filter((g) => !this.el.sess.value || g.session === this.el.sess.value)
      .sort((a, b) => String(b.started).localeCompare(String(a.started)));
    this.el.pick.innerHTML = list.map((g) => `<option value="${esc(g.id)}">${g.ended ? '✓ ' : '● '}${esc(clip(g.title, 44))}</option>`).join('') || '<option value="">No flows</option>';
    if (this.sel) this.el.pick.value = this.sel;
  }

  /* ---------- UI ---------- */
  bindUI() {
    const { board, sess, pick, follow, hist } = this.el;
    sess.addEventListener('change', () => { this.refreshPickers(); this.sel = this.newest(); this.render(true); });
    pick.addEventListener('change', () => { this.sel = pick.value; this.setFollow(false); this.render(true); });
    follow.addEventListener('click', () => this.setFollow(!this.follow));
    document.getElementById('z-in').addEventListener('click', () => this.zoomBy(1.2));
    document.getElementById('z-out').addEventListener('click', () => this.zoomBy(1 / 1.2));
    document.getElementById('z-fit').addEventListener('click', () => { this.setFollow(false); this.fit(true, true); });
    hist.addEventListener('click', () => this.toggleHistory());
    board.addEventListener('wheel', (e) => {
      e.preventDefault(); const r = board.getBoundingClientRect();
      // pinch (ctrlKey) or ⌘/ctrl+wheel zooms; plain wheel / trackpad swipe pans — vertical wheel scrolls sideways when the flow fits in height
      if (e.ctrlKey || e.metaKey) { this.zoomBy(Math.exp(-e.deltaY * 0.004), e.clientX - r.left, e.clientY - r.top); return; }
      const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? r.width : 1;
      let dx = e.deltaX * unit, dy = e.deltaY * unit;
      const fitsH = this.bounds && this.bounds.h * this.view.k <= r.height;
      if ((e.shiftKey || fitsH) && Math.abs(dx) < Math.abs(dy)) { dx = dy; dy = 0; }
      this.setFollow(false); this.view.x -= dx; this.view.y -= dy; this.applyView();
    }, { passive: false });
    let drag = null;
    board.addEventListener('pointerdown', (e) => {
      if (e.target.closest('.node')) return;
      drag = { x: e.clientX, y: e.clientY, vx: this.view.x, vy: this.view.y, moved: false };
      board.setPointerCapture(e.pointerId); board.classList.add('dragging');
    });
    board.addEventListener('pointermove', (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 4 && !drag.moved) { drag.moved = true; this.setFollow(false); }
      this.view.x = drag.vx + dx; this.view.y = drag.vy + dy; this.applyView();
    });
    this.bindMinimap();
    const end = () => { drag = null; board.classList.remove('dragging'); };
    board.addEventListener('pointerup', end); board.addEventListener('pointercancel', end);
    board.addEventListener('keydown', (e) => {
      const step = 60, map = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
      if (map[e.key]) { this.view.x += map[e.key][0]; this.view.y += map[e.key][1]; this.applyView(); e.preventDefault(); }
      else if (e.key === '+' || e.key === '=') this.zoomBy(1.2);
      else if (e.key === '-') this.zoomBy(1 / 1.2);
      else if (e.key === 'f') { this.setFollow(false); this.fit(true, true); }
    });
    this.el.world.addEventListener('click', (e) => {
      const el = e.target.closest('.node'); if (!el) return;
      const g = this.current(); const n = g && g.nodes.find((x) => x.id === el.dataset.id);
      if (n) this.openSheet(n, g);
    });
    document.getElementById('sheet-close').addEventListener('click', () => { this.el.sheet.hidden = true; });
    this.el.sheet.addEventListener('keydown', (e) => { if (e.key === 'Escape') this.el.sheet.hidden = true; });
    new ResizeObserver(() => { if (this.follow) this.fit(false); else this.applyView(); }).observe(board);
  }
  bindMinimap() {
    const { mini } = this.el; if (!mini) return;
    let drag = null;
    const go = (e) => {
      const m = mini.getBoundingClientRect(); if (!this.bounds || !m.width) return;
      const wx = ((e.clientX - m.left - drag.off) / m.width) * this.bounds.w; // world x under the window's left edge
      this.view.x = -wx * this.view.k; this.applyView();
    };
    mini.addEventListener('pointerdown', (e) => {
      if (!this.bounds) return;
      const win = this.el.miniWin.getBoundingClientRect();
      drag = { off: e.target === this.el.miniWin ? e.clientX - win.left : win.width / 2 };
      mini.setPointerCapture(e.pointerId); mini.classList.add('dragging'); this.setFollow(false); go(e);
    });
    mini.addEventListener('pointermove', (e) => { if (drag) go(e); });
    const end = () => { drag = null; mini.classList.remove('dragging'); };
    mini.addEventListener('pointerup', end); mini.addEventListener('pointercancel', end);
  }
  setFollow(on) {
    this.follow = on; this.el.follow.setAttribute('aria-pressed', String(on));
    if (on) { this.sel = this.newest(); this.render(true); }
  }
  zoomBy(f, cx, cy) {
    const r = this.el.board.getBoundingClientRect(); cx ??= r.width / 2; cy ??= r.height / 2;
    const k = Math.min(MAX_K, Math.max(MIN_K, this.view.k * f)); const s = k / this.view.k;
    this.view.x = cx - (cx - this.view.x) * s; this.view.y = cy - (cy - this.view.y) * s; this.view.k = k;
    this.applyView();
  }
  clampView() {
    // keep part of the flow on screen: a wide flow scrolls between its START (left) and END (right) edges
    const r = this.el.board.getBoundingClientRect(); if (!r.width || !this.bounds) return;
    const W = this.bounds.w * this.view.k, H = this.bounds.h * this.view.k, m = 16;
    this.view.x = W + 2 * m <= r.width ? (r.width - W) / 2 : Math.min(m, Math.max(r.width - W - m, this.view.x));
    this.view.y = H + 2 * m <= r.height ? (r.height - H) / 2 : Math.min(m, Math.max(r.height - H - m, this.view.y));
  }
  applyView(smooth = false) {
    this.clampView();
    const t = `translate(${this.view.x}px, ${this.view.y}px) scale(${this.view.k})`;
    const w = this.el.world;
    if (smooth && !reduced() && w.style.transform) w.animate([{ transform: w.style.transform }, { transform: t }], { duration: 420, easing: 'cubic-bezier(.2,.8,.2,1)' });
    w.style.transform = t;
    this.renderMinimap();
  }
  // Fit = fit the height (never below MIN_K) and show the START end; follow-live keeps the newest active card in view.
  fit(smooth, all = false) {
    const r = this.el.board.getBoundingClientRect(); if (!r.width || !this.bounds) return;
    const { w, h } = this.bounds;
    const k = Math.max(MIN_K, Math.min(1.05, (r.height - 24) / h, (r.width - 24) / w));
    let x = 16;
    const t = !all && this.follow && this.liveTarget(); // a picked / past flow opens at its START end
    if (t) x = Math.min(16, r.width - (t.x + t.w) * k - 40); // newest active card sits near the right edge, START side scrolls off
    this.view = { k, x, y: 8 };
    this.applyView(smooth);
  }
  liveTarget() {
    const g = this.current(); if (!g || !this.pos.size) return null;
    const live = g.nodes.filter((n) => n.kind === 'worker' && (n.state === 'working' || n.state === 'waiting'));
    const pick = (list) => list.reduce((a, n) => (!a || String(n.started || '') >= String(a.started || '') ? n : a), null);
    const n = pick(live) || g.nodes.reduce((a, m) => (!a || m.level > a.level ? m : a), null);
    return n ? this.pos.get(n.id) : null;
  }
  renderMinimap() {
    const { mini, miniWin } = this.el; if (!mini) return;
    const g = this.current(); const r = this.el.board.getBoundingClientRect();
    mini.hidden = !g || !this.bounds;
    if (mini.hidden || !r.width) return;
    const { w } = this.bounds, k = this.view.k;
    const left = Math.max(0, -this.view.x / k / w), width = Math.min(1, r.width / k / w);
    miniWin.style.left = (Math.min(left, 1 - width) * 100) + '%'; miniWin.style.width = (width * 100) + '%';
  }
  renderMinimapDots(g, pos) {
    const { mini, miniWin } = this.el; if (!mini || !this.bounds) return;
    const { w, h } = this.bounds;
    mini.querySelectorAll('.mm-dot').forEach((d) => d.remove());
    const frag = document.createDocumentFragment();
    for (const n of g.nodes) {
      const p = pos.get(n.id); if (!p) continue;
      const d = document.createElement('i');
      d.className = `mm-dot mm-${n.kind}`; d.dataset.state = n.state || '';
      d.style.left = (((p.x + p.w / 2) / w) * 100) + '%'; d.style.top = (((p.y + p.h / 2) / h) * 100) + '%';
      d.title = `${n.kind} ${n.label || ''}`;
      frag.appendChild(d);
    }
    mini.insertBefore(frag, miniWin);
  }
  current() { return this.replay ? this.replay.graph : this.graphs.get(this.sel); }

  /* ---------- layout + render ---------- */
  layout(g) {
    const cols = new Map();
    for (const n of g.nodes) { if (!cols.has(n.level)) cols.set(n.level, []); cols.get(n.level).push(n); }
    const levels = [...cols.keys()].sort((a, b) => a - b);
    const pos = new Map(); let x = PAD; let maxH = 0;
    const colInfo = levels.map((lv) => {
      const ns = cols.get(lv).sort((a, b) => a.lane - b.lane);
      const sizes = ns.map(nodeSize); const w = Math.max(...sizes.map((s) => s[0]));
      const h = sizes.reduce((a, s) => a + s[1], 0) + ROW_GAP * (ns.length - 1);
      maxH = Math.max(maxH, h); const info = { ns, sizes, w, h, x }; x += w + COL_GAP; return info;
    });
    for (const c of colInfo) {
      let y = PAD + 16 + (maxH - c.h) / 2;
      c.ns.forEach((n, i) => { const [w, h] = c.sizes[i]; pos.set(n.id, { x: c.x + (c.w - w) / 2, y, w, h }); y += h + ROW_GAP; });
    }
    return { pos, w: x - COL_GAP + PAD, h: maxH + PAD * 2 + 40 };
  }

  render(refit = false) {
    const g = this.current();
    this.el.empty.hidden = !!g;
    if (!g) { for (const el of this.nodeEls.values()) el.remove(); this.nodeEls.clear(); this.el.edges.innerHTML = ''; this.edgeEls.clear(); this.renderRepo(null); this.renderMinimap(); return; }
    if (this.renderedId !== g.id) {
      for (const el of this.nodeEls.values()) el.remove();
      for (const el of this.groupEls.values()) el.remove();
      this.nodeEls.clear(); this.edgeEls.clear(); this.groupEls.clear(); this.el.edges.innerHTML = ''; this.pos.clear();
      this.renderedId = g.id; refit = true;
    }
    const { pos, w, h } = this.layout(g); this.bounds = { w, h };
    const anim = !reduced(); const seen = new Set();
    for (const n of g.nodes) {
      seen.add(n.id); const p = pos.get(n.id); let el = this.nodeEls.get(n.id); const s = sig(n);
      if (!el) {
        el = document.createElement('div'); el.dataset.id = n.id; el.tabIndex = 0;
        el.setAttribute('role', 'button');
        this.el.world.appendChild(el); this.nodeEls.set(n.id, el);
        this.paint(el, n, s);
        el.animate(anim ? [{ transform: 'scale(.4)', opacity: 0 }, { transform: 'scale(1)', opacity: 1 }] : [{ opacity: 0 }, { opacity: 1 }],
          { duration: 380, easing: anim ? SPRING : 'ease-out' });
      } else if (el._sig !== s) {
        const was = el._state; const oldTicks = el._ticks || {};
        this.paint(el, n, s);
        if (was !== n.state) this.stateAnim(el, n.state);
        if (n.kind === 'ledger' && anim) {
          el.querySelectorAll('.tick').forEach((t) => { if (oldTicks[t.dataset.id] && oldTicks[t.dataset.id] !== t.dataset.s) t.animate([{ transform: 'scale(1.8)' }, { transform: 'scale(1)' }], { duration: 380, easing: SPRING }); });
        }
      }
      const old = this.pos.get(n.id);
      el.style.left = p.x + 'px'; el.style.top = p.y + 'px'; el.style.width = p.w + 'px'; el.style.height = p.h + 'px';
      if (old && anim && (old.x !== p.x || old.y !== p.y)) el.animate([{ translate: `${old.x - p.x}px ${old.y - p.y}px` }, { translate: '0 0' }], { duration: 420, easing: SPRING });
      if (n.state === 'working' && n.kind === 'worker') this.breathe(el, true); else this.breathe(el, false);
    }
    for (const [id, el] of this.nodeEls) if (!seen.has(id)) { el.remove(); this.nodeEls.delete(id); }
    this.pos = pos;
    this.renderGroups(g, pos);
    this.renderEdges(g, pos, w, h, anim);
    this.renderRepo(g);
    this.renderMinimapDots(g, pos);
    if (refit || this.follow) this.fit(!refit); else this.applyView();
  }

  paint(el, n, s) {
    const cls = n.kind === 'start' || n.kind === 'end' ? `n-pill ${n.kind}` : `n-${n.kind}`;
    el.className = `node ${cls}${n.state === 'done' ? ' done' : ''}${n.source === 'codex' || /codex/i.test((n.worker || {}).type || '') ? ' codex' : ''}`;
    el.dataset.state = n.state || '';
    el.setAttribute('aria-label', `${n.kind} ${n.label || ''} ${n.state || ''}`);
    el.innerHTML = nodeHTML(n) + '<i class="flash"></i>';
    el._sig = s; el._state = n.state;
    if (n.kind === 'ledger') { el._ticks = {}; (n.items || []).forEach((i) => { el._ticks[i.id] = i.state === 'done' ? 'done' : i.state === 'waiting' ? 'waiting' : i.state === 'progress' ? 'progress' : 'open'; }); }
  }
  stateAnim(el, state) {
    if (reduced()) { el.animate([{ opacity: 0.5 }, { opacity: 1 }], { duration: 300 }); return; }
    if (state === 'failed') el.animate([{ translate: '0 0' }, { translate: '-9px 0' }, { translate: '9px 0' }, { translate: '-6px 0' }, { translate: '6px 0' }, { translate: '0 0' }], { duration: 460, easing: 'ease-in-out' });
    if (state === 'done') {
      const f = el.querySelector('.flash');
      if (f) f.animate([{ opacity: 0 }, { opacity: 0.6 }, { opacity: 0 }], { duration: 700, easing: 'ease-out' });
      el.animate([{ transform: 'scale(1)' }, { transform: 'scale(1.06)' }, { transform: 'scale(1)' }], { duration: 420, easing: SPRING });
    }
  }
  breathe(el, on) {
    if (on && !el._breathe && !reduced()) {
      el._breathe = el.animate([{ scale: '1' }, { scale: '1.015' }], { duration: 800, direction: 'alternate', iterations: Infinity, easing: 'ease-in-out' });
    } else if (!on && el._breathe) { el._breathe.cancel(); el._breathe = null; }
  }
  renderGroups(g, pos) {
    const groups = new Map();
    for (const n of g.nodes) if (n.group) { if (!groups.has(n.group)) groups.set(n.group, []); groups.get(n.group).push(pos.get(n.id)); }
    for (const [k, el] of this.groupEls) if (!groups.has(k)) { el.remove(); this.groupEls.delete(k); }
    for (const [name, ps] of groups) {
      const x0 = Math.min(...ps.map((p) => p.x)) - 18, y0 = Math.min(...ps.map((p) => p.y)) - 26;
      const x1 = Math.max(...ps.map((p) => p.x + p.w)) + 18, y1 = Math.max(...ps.map((p) => p.y + p.h)) + 22;
      let el = this.groupEls.get(name);
      if (!el) { el = document.createElement('div'); el.className = 'group-box'; el.innerHTML = `<span>⛭ ${esc(name)}</span>`; this.el.edges.after(el); this.groupEls.set(name, el); }
      Object.assign(el.style, { left: x0 + 'px', top: y0 + 'px', width: x1 - x0 + 'px', height: y1 - y0 + 'px' });
    }
  }
  renderEdges(g, pos, w, h, anim) {
    const svg = this.el.edges; svg.setAttribute('width', w); svg.setAttribute('height', h + 120);
    const want = new Map(); const byId = new Map(g.nodes.map((n) => [n.id, n]));
    for (const e of g.edges) {
      const a = pos.get(e.from), b = pos.get(e.to); if (!a || !b) continue;
      const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2, dx = Math.max(40, (x2 - x1) / 2);
      const src = byId.get(e.from) || {};
      const cls = e.kind === 'verdict' ? `e-verdict${src.state === 'failed' ? ' fail' : ''}` : e.kind === 'answer' ? 'e-answer' : '';
      want.set(`${e.from}>${e.to}`, { d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`, cls });
    }
    // failed verdict → curved back-edge to the worker column before it ("fail → back to builder")
    for (const n of g.nodes) {
      if (n.kind !== 'decision' || n.state !== 'failed') continue;
      const back = g.nodes.find((m) => m.kind === 'worker' && m.level === n.level - 1); if (!back) continue;
      const a = pos.get(n.id), b = pos.get(back.id); const ya = a.y + a.h - 10, yb = b.y + b.h, low = Math.max(ya, yb) + 70;
      want.set(`${n.id}<${back.id}`, { d: `M${a.x + a.w / 2},${ya} C${a.x + a.w / 2},${low} ${b.x + b.w / 2},${low} ${b.x + b.w / 2},${yb}`, cls: 'e-verdict fail' });
    }
    for (const [k, pair] of this.edgeEls) if (!want.has(k)) { pair.forEach((p) => p.remove()); this.edgeEls.delete(k); }
    for (const [k, { d, cls }] of want) {
      let pair = this.edgeEls.get(k);
      if (!pair) {
        const ns = 'http://www.w3.org/2000/svg';
        const sh = document.createElementNS(ns, 'path'); sh.setAttribute('class', 'shadow');
        const p = document.createElementNS(ns, 'path');
        svg.append(sh, p); pair = [sh, p]; this.edgeEls.set(k, pair);
        sh.setAttribute('d', d); sh.setAttribute('transform', 'translate(3,3)'); p.setAttribute('d', d); p.setAttribute('class', cls);
        if (anim) {
          for (const el of pair) {
            const len = el.getTotalLength ? el.getTotalLength() : 300;
            if (cls.includes('e-verdict')) { el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 500 }); continue; }
            el.style.strokeDasharray = `${len}`;
            const a = el.animate([{ strokeDashoffset: len }, { strokeDashoffset: 0 }], { duration: 500, easing: 'ease-out', delay: 120 });
            a.onfinish = () => { el.style.strokeDasharray = ''; };
          }
        }
        continue;
      }
      pair[0].setAttribute('d', d); pair[1].setAttribute('d', d); pair[1].setAttribute('class', cls);
    }
  }
  renderRepo(g) {
    const list = (g && g.repo) || [];
    this.el.repo.innerHTML = list.slice().reverse().map((r) => {
      const c = /commit/.test(r.change) ? 'commit' : /switch|branch|checkout/.test(r.change) ? 'switch' : '';
      const t = r.ts ? new Date(r.ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
      return `<span class="chip ${c}" title="${esc(r.summary)}">${c === 'commit' ? '◉' : c === 'switch' ? '⑂' : '✎'} ${esc(r.repo)}${r.branch ? '@' + esc(r.branch) : ''} · ${esc(clip(r.summary, 48))} <time>${t}</time></span>`;
    }).join('');
  }
  tick() {
    const g = this.current(); if (!g || document.hidden) return;
    for (const n of g.nodes) {
      if (n.kind !== 'worker' || n.state !== 'working') continue;
      const el = this.nodeEls.get(n.id); const s = el && el.querySelector('.nw-el'); if (s) s.textContent = elapsed(n);
    }
  }

  /* ---------- side sheet ---------- */
  async openSheet(n, g) {
    const { sheet } = this.el; const body = document.getElementById('sheet-body');
    document.getElementById('sheet-title').textContent = n.kind === 'worker' ? n.label : `${n.kind}: ${n.label}`;
    document.getElementById('sheet-sub').textContent = [n.worker && n.worker.type, n.model, n.state, elapsed(n), n.tokens ? fmtTok(n.tokens) + ' tok' : ''].filter(Boolean).join(' · ');
    sheet.hidden = false;
    const report = n.report ? `<div class="report-card"><h3>Hand-back</h3><div class="md">${md(n.report)}</div></div>` : '';
    const extra = n.kind === 'ledger' ? (n.items || []).map((i) => `<div class="sys-line">${esc(i.id)} · ${esc(i.state)} · ${esc(i.text)}${i.evidence ? ' — ' + esc(i.evidence) : ''}</div>`).join('')
      : n.sub ? `<div class="bubble md">${md(n.sub)}</div>` : '';
    body.innerHTML = report + extra + (n.kind === 'worker' ? '<div class="sys-line">Loading transcript…</div>' : '');
    document.getElementById('sheet-close').focus();
    if (n.kind !== 'worker') return;
    const id = n.agent_id || n.tool_use_id || n.id;
    try {
      const t = await this.api(`/api/sessions/claude/${encodeURIComponent(id)}`);
      const msgs = (t && t.messages) || [];
      const html = msgs.slice(-200).map((m) => {
        if (m.tool) return `<div class="tool t-${/bash/i.test(m.tool) ? 'bash' : /edit|write/i.test(m.tool) ? 'edit' : 'read'}"><div class="tool-head"><span class="tool-icon">⚙</span><span class="tool-name">${esc(m.tool)}</span><span class="tool-input">${esc(clip(typeof m.input === 'string' ? m.input : JSON.stringify(m.input || ''), 120))}</span></div></div>`;
        return `<div class="msg msg-${m.role === 'user' ? 'user' : 'assistant'}"><div class="bubble md">${md(clip(m.text || '', 4000))}</div></div>`;
      }).join('');
      body.innerHTML = report + extra + (html || '<div class="sys-line">Transcript is empty.</div>');
    } catch (e) {
      body.innerHTML = report + extra + `<div class="sys-line">Transcript not available (${esc(e.message || e)}).</div>`;
    }
  }

  /* ---------- history replay ---------- */
  toggleHistory() {
    const on = this.el.hist.getAttribute('aria-pressed') !== 'true';
    this.el.hist.setAttribute('aria-pressed', String(on)); this.el.scrub.hidden = !on;
    if (!on) { this.stopReplay(); this.replay = null; this.render(true); return; }
    if (!this.histBound) this.bindHistory();
    if (!this.el.date.value) this.el.date.value = new Date().toISOString().slice(0, 10);
    this.loadHistory();
  }
  bindHistory() {
    this.histBound = true; this.speed = 1;
    this.el.date.addEventListener('change', () => this.loadHistory());
    this.el.play.addEventListener('click', () => (this.timer ? this.stopReplay() : this.playReplay()));
    this.el.range.addEventListener('input', () => { this.stopReplay(); this.seek(Number(this.el.range.value)); });
    this.el.scrub.querySelectorAll('[data-speed]').forEach((b) => b.addEventListener('click', () => {
      this.speed = Number(b.dataset.speed);
      this.el.scrub.querySelectorAll('[data-speed]').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    }));
  }
  async loadHistory() {
    this.stopReplay();
    let evs = [];
    try { evs = await this.api(`/api/history?date=${encodeURIComponent(this.el.date.value)}`) || []; } catch (e) { evs = []; }
    this.replay = { events: evs, i: 0, fold: new FlowFold(), graph: null };
    this.el.range.max = String(evs.length); this.el.range.value = '0';
    this.seek(0);
  }
  seek(i) {
    const r = this.replay; if (!r) return;
    if (i < r.i) { r.fold = new FlowFold(); r.i = 0; }
    let last = r.graph ? r.graph.id : null;
    for (; r.i < i && r.i < r.events.length; r.i++) {
      const ev = { ...r.events[r.i] }; delete ev.flow; r.fold.fold(ev); if (ev.flow) last = ev.flow;
    }
    r.graph = last ? r.fold.get(last) : null;
    this.el.range.value = String(r.i); this.el.pos.textContent = `${r.i} / ${r.events.length}`;
    this.render();
  }
  playReplay() {
    const r = this.replay; if (!r || !r.events.length) return;
    if (r.i >= r.events.length) this.seek(0);
    this.el.play.innerHTML = '&#10074;&#10074;';
    const step = () => {
      if (!this.replay || r.i >= r.events.length) { this.stopReplay(); return; }
      const a = tsec(r.events[r.i - 1] ? r.events[r.i - 1].ts : r.events[r.i].ts), b = tsec(r.events[r.i].ts);
      this.seek(r.i + 1);
      const gap = Math.min(1500, Math.max(40, (b - a) * 1000)) / this.speed;
      this.timer = setTimeout(step, gap);
    };
    this.timer = setTimeout(step, 10);
  }
  stopReplay() { clearTimeout(this.timer); this.timer = null; if (this.el.play) this.el.play.innerHTML = '&#9654;'; }
}
