// troupe home — Control Room: live host strip, task groups with per-task sparklines (last 30 min,
// client-side), and buttons ONLY from each task's `actions` (the server's allow-list). Every action needs a confirm
// dialog and an on-screen tap; ALEX can only suggest. Polls GET /api/sys every 2 s while visible, 10 s hidden.
import { api, on, connect, toast, confirmDlg, esc, chrome, DEMO, deskHref, homeHref } from './home.js';
import { normHost, normTask, fmtBytes, fmtRate, fmtUp, avg, tone, demoSuggestion } from './widgets/system.js';

const $ = (id) => document.getElementById(id);
const WINDOW = 30 * 60 * 1000;
const LABEL = { pause: 'Pause', resume: 'Resume', stop: 'Stop', force_stop: 'Force stop' };
const LOCK = '<svg class="lock" width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2a5 5 0 0 0-5 5v3H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8a2 2 0 0 0-2-2h-1V7a5 5 0 0 0-5-5Zm-3 8V7a3 3 0 1 1 6 0v3H9Z"/></svg>';
const C = { snap: null, at: 0, hist: new Map(), results: new Map(), sugs: new Map(), showAllSys: false, timer: null, fails: 0 };
const key = (t) => `${t.pid}:${t.start}`;

/* ---------- sampling ---------- */
async function tick() {
  clearTimeout(C.timer);
  try {
    const s = await api('/api/sys'); C.snap = s; C.at = Date.now(); C.fails = 0; record(s); draw();
  } catch (e) {
    C.fails++; $('ctl-sub').textContent = `Can't read the system: ${e.message}${C.snap ? ' — showing the last sample' : ''}`;
    if (!C.snap) $('groups').innerHTML = `<div class="panel off"><b>Control Room not reachable</b><span>The Face server serves /api/sys once the system monitor is installed. Nothing here can act until it answers.</span></div>`;
  }
  C.timer = setTimeout(tick, document.hidden ? 10000 : 2000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
function record(s) {
  const now = Date.now(), live = new Set();
  if (DEMO && !C.hist.size) backfill(s, now);
  for (const g of s.groups || []) for (const t0 of g.tasks || []) {
    const t = normTask(t0); const k = key(t); live.add(k);
    const h = C.hist.get(k) || []; h.push([now, t.cpu, t.rss]); while (h.length && h[0][0] < now - WINDOW) h.shift(); C.hist.set(k, h);
  }
  for (const k of C.hist.keys()) if (!live.has(k) && (C.hist.get(k).at(-1) || [0])[0] < now - WINDOW) C.hist.delete(k);
}

function backfill(s, now) { // demo only: 30 synthetic minutes so the sparklines have a shape
  for (const g of s.groups || []) for (const t0 of g.tasks || []) {
    const t = normTask(t0); const seed = Number(t.pid) % 7;
    C.hist.set(key(t), Array.from({ length: 90 }, (_, i) => [now - WINDOW + i * 20000, Math.max(0, t.cpu * (0.6 + 0.5 * Math.abs(Math.sin(i / (5 + seed))))), t.rss]));
  }
}

/* ---------- drawing ---------- */
function spark(k) {
  const h = C.hist.get(k) || []; if (h.length < 2) return '<svg viewBox="0 0 110 34" preserveAspectRatio="none" aria-hidden="true"></svg>';
  const now = Date.now(), max = Math.max(10, ...h.map((p) => p[1]));
  const pts = h.map(([t, c]) => `${(((t - (now - WINDOW)) / WINDOW) * 110).toFixed(1)},${(33 - (c / max) * 31).toFixed(1)}`);
  const first = pts[0].split(',')[0], last = pts[pts.length - 1].split(',')[0];
  return `<svg viewBox="0 0 110 34" preserveAspectRatio="none" role="img" aria-label="CPU, last 30 minutes, peak ${max.toFixed(0)}%"><polygon points="${first},34 ${pts.join(' ')} ${last},34"/><polyline points="${pts.join(' ')}"/></svg>`;
}
function tile(cls, title, val, extra = '') { return `<div class="panel ${cls}"><h3>${title}</h3><div class="val">${val}</div>${extra}</div>`; }
function drawStrip(hh) {
  const h = normHost(hh); const cpu = avg(h.cores); const all = (C.snap.groups || []).flatMap((g) => g.tasks || []).map(normTask);
  const top = [...all].sort((a, b) => b.rss - a.rss).slice(0, 3);
  $('strip').innerHTML = [
    tile('cpu', `CPU · ${h.cores.length} cores`, `${Math.round(cpu)}<span class="muted" style="font-size:15px">% avg</span>`,
      `<div class="cores" style="margin-top:10px">${h.cores.map((c, i) => `<i style="height:${Math.max(4, c)}%" title="core ${i}: ${Math.round(c)}%"></i>`).join('')}</div>`),
    tile('', 'Load', h.load[0] != null ? h.load[0].toFixed(2) : '–', `<div class="muted small">${h.load.slice(1).filter((x) => x != null).map((x) => x.toFixed(2)).join(' · ')} · 1 / 5 / 15 min${h.cores.length && h.load[0] > 0.8 * h.cores.length ? ' · <b style="color:var(--warn)">busy</b>' : ''}</div>`),
    tile('', 'Memory', fmtBytes(h.ram.used),
      `<div class="muted small">of ${fmtBytes(h.ram.total)}</div><div class="bar ${tone(h.ram.pct || 0)}" style="margin-top:8px"><i style="width:${(h.ram.pct || 0).toFixed(0)}%"></i></div><div class="muted small" style="margin-top:6px">swap ${fmtBytes(h.swap.used)} / ${fmtBytes(h.swap.total)}</div>`),
    tile('', 'Disk I/O', `<span style="font-size:18px">↓ ${fmtRate(h.disk.r)}<br>↑ ${fmtRate(h.disk.w)}</span>`),
    tile('', 'Network', `<span style="font-size:18px">↓ ${fmtRate(h.net.rx)}<br>↑ ${fmtRate(h.net.tx)}</span>`),
    tile('', 'Temp · battery', `${h.temp != null ? `${h.temp}°C` : '<span class="muted">no sensor</span>'}`, `<div class="muted small">${h.battery ? `battery ${Math.round(h.battery.pct)}%${h.battery.charging ? ' · charging' : ''}` : 'no battery reading'}</div>`),
    tile('', 'Biggest (RAM)', '', `<ul class="list small">${top.map((t) => `<li class="row" style="padding:4px 0"><span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(t.name)}</span><span class="muted">${fmtBytes(t.rss)}</span></li>`).join('')}</ul>`),
  ].join('');
}
function taskRow(t, readOnly) {
  const k = key(t); const r = C.results.get(k);
  const acts = readOnly ? [] : t.actions; // buttons only from the server's list
  return `<div class="task${t.paused || t.state === 'paused' ? ' paused' : ''}" data-k="${esc(k)}">
    <div class="nm">${readOnly || !acts.length ? LOCK : ''}<span title="${esc(t.cmd || '')}">${esc(t.name)}</span>${t.repo ? `<span class="tag acc">${esc(t.repo)}</span>` : ''}${t.user && t.user !== 'me' && readOnly ? `<span class="tag">${esc(t.user)}</span>` : ''}</div>
    ${spark(k)}
    <div><div class="cmdl" title="${esc(t.cmd || '')}">${esc(t.cmd || '')}</div>
      <div class="nums"><span>CPU <b>${t.cpu.toFixed(1)}%</b></span><span>RAM <b>${fmtBytes(t.rss)}</b></span><span>up <b>${fmtUp(t.uptime)}</b></span><span>pid ${esc(t.pid)}</span></div></div>
    ${acts.length || r ? `<div class="acts">${acts.map((a) => `<button class="btn ${a === 'force_stop' || a === 'stop' ? 'danger' : ''}" data-a="${a}">${LABEL[a]}</button>`).join('')}
      ${r ? `<span class="res" style="color:var(${r.ok ? '--good' : '--bad'})">${r.ok ? '✓' : '✕'} ${esc(r.reason || (r.ok ? 'done' : 'refused'))}</span>` : ''}</div>` : ''}
  </div>`;
}
function draw() {
  if (!C.snap || document.querySelector('dialog[open]')) return;
  const s = C.snap; drawStrip(s.host || {});
  const groups = (s.groups || []).map((g) => ({ ...g, tasks: (g.tasks || []).map(normTask).sort((a, b) => b.cpu - a.cpu) }));
  const isSys = (g) => g.key === 'system' || g.readonly || g.read_only;
  groups.sort((a, b) => isSys(a) - isSys(b));
  const focus = document.activeElement?.closest?.('[data-k]') && { k: document.activeElement.closest('[data-k]').dataset.k, a: document.activeElement.dataset.a };
  $('groups').innerHTML = groups.map((g) => {
    const ro = isSys(g); const list = ro && !C.showAllSys ? g.tasks.slice(0, 6) : g.tasks;
    const cpu = g.tasks.reduce((x, t) => x + t.cpu, 0), ram = g.tasks.reduce((x, t) => x + t.rss, 0);
    return `<article class="panel" data-g="${esc(g.key)}"><h3>${ro ? LOCK : ''}${esc(g.label || g.key)} <span class="spacer"></span><span class="tag">${g.tasks.length}</span><span class="tag">${cpu.toFixed(1)}% · ${fmtBytes(ram)}</span></h3>
      ${ro ? `<p class="ro-note">Read-only — no buttons, ever. ${Number(s.protected_count) || 0} protected tasks (session, display, audio, VPN, security agents, package managers, the Face itself).</p>` : ''}
      ${list.map((t) => taskRow(t, ro)).join('') || '<div class="wait">Nothing running.</div>'}
      ${ro && g.tasks.length > 6 ? `<button class="btn ghost more-sys">${C.showAllSys ? 'Show fewer' : `Show all ${g.tasks.length}`}</button>` : ''}</article>`;
  }).join('') || '<div class="panel wait">No task groups reported.</div>';
  if (focus) $('groups').querySelector(`[data-k="${CSS.escape(focus.k)}"] ${focus.a ? `[data-a="${focus.a}"]` : ''}`)?.focus();
  const h = normHost(s.host || {});
  $('ctl-sub').textContent = `${DEMO ? 'Demo · ' : ''}Live · every ${document.hidden ? 10 : 2} s · CPU ${Math.round(avg(h.cores))}% · RAM ${Math.round(h.ram.pct || 0)}% · ${groups.reduce((x, g) => x + g.tasks.length, 0)} tasks shown`;
}

/* ---------- actions (allow-listed, confirmed, tapped) ---------- */
function findTask(pid, start) {
  for (const g of (C.snap && C.snap.groups) || []) for (const t0 of g.tasks || []) {
    const t = normTask(t0); if (String(t.pid) === String(pid) && (start == null || Math.abs(Number(t.start) - Number(start)) < 0.01)) return { t, g };
  }
  return null;
}
async function run(t, g, action, why = '') {
  const name = `${t.name} (pid ${t.pid}${t.repo ? ', ' + t.repo : ''})`;
  const text = {
    pause: `Pause ${name}? It freezes (SIGSTOP) until you resume it.`,
    resume: `Resume ${name}? (SIGCONT)`,
    stop: `Stop ${name}? It gets a graceful stop first (SIGTERM, up to 10 s).${g && g.key === 'editor' ? ' The editor may restart it.' : ''}${g && g.key === 'ai' ? ' Interactive sessions are interrupted so they save.' : ''}`,
    force_stop: `Force stop ${name}? SIGKILL — anything unsaved in it is lost.`,
  }[action];
  if (!(await confirmDlg(`${LABEL[action]} ${t.name}?`, `${why ? why + ' ' : ''}${text}`, LABEL[action], action === 'stop' || action === 'force_stop'))) return null;
  let r;
  try { r = await api('/api/sys/action', { method: 'POST', body: { pid: t.pid, start: t.start, action } }); } catch (e) { r = { ok: false, reason: e.message }; }
  r = r || { ok: false, reason: 'no answer' };
  C.results.set(key(t), r); setTimeout(() => { C.results.delete(key(t)); draw(); }, 30000);
  toast(`${LABEL[action]} ${t.name}: ${r.ok ? 'done' : 'refused'}${r.reason ? ' — ' + r.reason : ''}`, r.ok ? 'good' : 'bad', 5200);
  tick(); return r;
}
$('groups').addEventListener('click', (e) => {
  if (e.target.closest('.more-sys')) { C.showAllSys = !C.showAllSys; draw(); return; }
  const b = e.target.closest('button[data-a]'); const row = e.target.closest('[data-k]'); if (!b || !row) return;
  const [pid, start] = row.dataset.k.split(':'); const f = findTask(pid, start);
  if (!f || !f.t.actions.includes(b.dataset.a)) { toast('That task changed — nothing was done.', 'bad'); draw(); return; }
  run(f.t, f.g, b.dataset.a);
});

/* ---------- ALEX suggestions: cards with a Confirm tap ---------- */
function addSuggestion(n) {
  const acts = (n.actions || []).map((a) => (a.pid != null ? a : a.sys ? { ...a.sys, label: a.label } : null)).filter((a) => a && LABEL[a.action]);
  if (!acts.length) return;
  C.sugs.set(String(n.id), { ...n, acts }); drawSugs();
}
function drawSugs() {
  $('sugs').innerHTML = [...C.sugs.values()].map((n) => `<div class="panel sug" data-id="${esc(n.id)}"><span class="dot warn"></span><p><b>ALEX suggests:</b> ${esc(n.text || '')}<br><span class="muted small">Voice can't confirm this — only your tap.</span></p>
    ${n.acts.map((a, i) => `<button class="btn tap" data-i="${i}">Confirm · ${esc(a.label || LABEL[a.action])}</button>`).join('')}<button class="btn ghost" data-x="1">Dismiss</button></div>`).join('');
}
$('sugs').addEventListener('click', async (e) => {
  const card = e.target.closest('[data-id]'); const b = e.target.closest('button'); if (!card || !b) return;
  const n = C.sugs.get(card.dataset.id); if (!n) return;
  if (b.dataset.x) { C.sugs.delete(card.dataset.id); drawSugs(); return; }
  const a = n.acts[+b.dataset.i]; const f = findTask(a.pid, a.start);
  if (!f || !f.t.actions.includes(a.action)) { toast('That suggestion no longer matches a task you can act on — nothing was done.', 'bad', 5200); C.sugs.delete(card.dataset.id); drawSugs(); return; }
  const r = await run(f.t, f.g, a.action, n.text);
  if (r) { C.sugs.delete(card.dataset.id); drawSugs(); }
});

/* ---------- boot ---------- */
chrome();
$('btn-home').href = homeHref(); $('btn-desk').href = deskHref();
on('notification', (ev) => addSuggestion(ev.data || {}));
on('ui_command', (ev) => { const d = ev.data && ev.data.action ? ev.data : ev; const a = d.args || {}; if (d.action === 'open' && /^(go )?(back )?(to )?(the )?home( tab| screen)?$/i.test(String(d.target || ''))) { location.href = homeHref(); return; } if (d.action === 'show' &&/suggest/.test(a.kind || '')) addSuggestion({ id: a.id || `s${Date.now()}`, text: a.text, actions: a.actions || [{ pid: a.pid, start: a.start, action: a.sys_action || 'stop', label: a.label }] }); });
on('sys_action', (ev) => { const d = ev.data || {}; if (d.pid != null) toast(`${d.action || 'action'} on pid ${d.pid}: ${typeof d.result === 'object' ? (d.result.ok ? 'done' : d.result.reason || 'refused') : d.result || ''}`); });
connect(DEMO ? [[1500, { kind: 'notification', data: demoSuggestion() }]] : []);
tick();
