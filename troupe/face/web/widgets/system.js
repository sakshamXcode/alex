// troupe home — System widget (compact Control Room) + the shapes and synthetic demo data that
// control.js shares. Reads GET /api/sys; tolerant of field names until sysmon.py settles. No buttons here.

const pick = (o, ...ks) => { if (!o || typeof o !== 'object') return null; for (const k of ks) if (o[k] != null) return o[k]; return null; };
const n = (v) => (v == null || v === '' || Number.isNaN(Number(v)) ? null : Number(v));

export function fmtBytes(b) {
  b = n(b); if (b == null) return '–';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0;
  while (Math.abs(b) >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b >= 100 || i === 0 ? Math.round(b) : b.toFixed(1)} ${u[i]}`;
}
export const fmtRate = (b) => (n(b) == null ? '–' : `${fmtBytes(b)}/s`);
export function fmtUp(s) {
  s = n(s); if (s == null) return '–';
  if (s < 60) return `${Math.round(s)}s`; if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`; return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
}
const mb = (o, k) => { const v = n(pick(o, k)); if (v != null) return v; const m = n(pick(o, `${k}_mb`)); return m == null ? null : m * 1048576; };

/* ---------- shape normalisers (one place to adjust when /api/sys changes) ---------- */
export function normHost(h = {}) {
  const ram = h.ram || {}, swap = h.swap || {};
  const memOf = (o) => {
    const total = mb(o, 'total'); let used = mb(o, 'used');
    if (used == null && total != null) { const av = mb(o, 'available') ?? mb(o, 'free'); if (av != null) used = total - av; }
    if (used == null && total != null && n(o.percent) != null) used = (total * n(o.percent)) / 100;
    return { used, total, pct: total ? (100 * used) / total : n(o.percent) };
  };
  let temp = h.temp;
  if (Array.isArray(temp)) temp = temp.reduce((m, t) => Math.max(m, n(pick(t, 'c', 'temp', 'value')) ?? -1), -1);
  else if (temp && typeof temp === 'object') temp = n(pick(temp, 'max', 'cpu', 'c', 'value'));
  temp = n(temp); if (temp != null && temp < 0) temp = null;
  let bat = h.battery;
  if (bat != null && typeof bat !== 'object') bat = { percent: bat };
  if (bat) { const st = String(pick(bat, 'status') || '').toLowerCase(); bat = { pct: n(pick(bat, 'percent', 'capacity', 'pct')), charging: bat.charging === true || st.includes('charg') && !st.includes('dis') }; if (bat.pct == null) bat = null; }
  const d = h.disk_io || {}, net = h.net || {};
  const load = Array.isArray(h.load) ? h.load.map(n) : h.load && typeof h.load === 'object' ? [n(pick(h.load, '1', 'l1', 'one')), n(pick(h.load, '5', 'l5', 'five')), n(pick(h.load, '15', 'l15', 'fifteen'))] : [n(h.load)];
  return {
    cores: (h.cpu_per_core || []).map((c) => n(typeof c === 'object' ? pick(c, 'pct', 'percent', 'cpu') : c) ?? 0),
    load, ram: memOf(ram), swap: memOf(swap), temp, battery: bat,
    disk: { r: n(pick(d, 'read_bps', 'read', 'read_bytes_s', 'r')), w: n(pick(d, 'write_bps', 'write', 'write_bytes_s', 'w')) },
    net: { rx: n(pick(net, 'rx_bps', 'rx', 'recv', 'in')), tx: n(pick(net, 'tx_bps', 'tx', 'sent', 'out')) },
  };
}
export function normTask(t = {}) {
  return {
    ...t, pid: t.pid, start: t.start, name: t.name || (t.cmd || '').split(/\s+/)[0] || `pid ${t.pid}`,
    cpu: n(t.cpu) ?? 0, rss: mb(t, 'rss') ?? 0, uptime: n(t.uptime), repo: t.repo || '',
    actions: Array.isArray(t.actions) ? t.actions.filter((a) => ['pause', 'resume', 'stop', 'force_stop'].includes(a)) : [],
  };
}
export const avg = (a) => (a.length ? a.reduce((s, x) => s + x, 0) / a.length : 0);
export const tone = (p) => (p >= 85 ? 'bad' : p >= 65 ? 'warn' : '');

/* ---------- synthetic demo data (?demo=1, no server) ---------- */
const now = () => Date.now() / 1000;
const boot = now() - 6 * 3600;
const T = (pid, name, cmd, cpu, rssMb, upMin, repo, group, actions, user = 'me') => ({ pid, start: boot + pid / 10, name, cmd, user, cpu, rss: rssMb * 1048576, upMin, repo, group, actions, base: cpu });
const DEMO_GROUPS = [
  ['fastapi', 'FastAPI / uvicorn services'], ['celery', 'Celery workers / beat'], ['dev', 'Local dev servers & scripts'],
  ['ai', 'AI workers'], ['troupe', 'troupe / ALEX parts'], ['editor', 'Editor helpers'], ['system', 'System (read-only)'],
];
const demoTasks = [
  T(41210, 'uvicorn', 'uvicorn app.main:app --port 8000 --reload', 3.2, 182, 95, 'acme-api', 'fastapi', ['stop']),
  T(41388, 'celery worker', 'celery -A app.worker worker -l info -c 4', 11.5, 2150, 240, 'acme-api', 'celery', ['pause', 'stop']),
  T(41390, 'celery beat', 'celery -A app.worker beat', 0.3, 96, 240, 'acme-api', 'celery', ['stop']),
  T(52011, 'vite', 'node node_modules/.bin/vite --port 5173', 1.8, 240, 42, 'acme-web', 'dev', ['pause', 'stop']),
  T(52950, 'claude', 'claude --resume 3f2a…', 6.4, 310, 58, 'acme-web', 'ai', ['pause', 'stop']),
  T(30777, 'alex-ears', 'python3 -m troupe.alex.ears', 1.1, 38, 360, 'troupe', 'troupe', ['pause', 'stop']),
  T(30780, 'troupe face', 'python3 -m troupe face', 0.6, 52, 360, 'troupe', 'troupe', []),
  T(28800, 'cloudcode_cli', 'cloudcode_cli duet', 0.9, 1840, 360, '', 'editor', ['stop']),
  T(812, 's1-agent', '/opt/sentinelone/bin/s1-agent', 12.6, 410, 360, '', 'system', [], 'root'),
  T(1450, 'gnome-shell', '/usr/bin/gnome-shell', 4.2, 520, 360, '', 'system', []),
  T(1302, 'pipewire', '/usr/bin/pipewire', 0.4, 22, 360, '', 'system', []),
  T(990, 'forticlient', '/opt/forticlient/fortitray', 0.2, 64, 360, '', 'system', [], 'root'),
  T(1, 'systemd', '/sbin/init splash', 0.0, 14, 360, '', 'system', [], 'root'),
];
const failOnce = new Set([41388]);
export function demoSnapshot() {
  const t = now();
  const w = (base, k) => Math.max(0, base * (0.75 + 0.5 * Math.abs(Math.sin(t / (7 + k)))) + (Math.random() - 0.5) * base * 0.15);
  const cores = Array.from({ length: 12 }, (_, i) => Math.round(Math.max(1, Math.min(98, 14 + 30 * Math.abs(Math.sin(t / (9 + i) + i)) + (i === 3 ? 25 : 0)))));
  const groups = DEMO_GROUPS.map(([key, label]) => ({
    key, label,
    tasks: demoTasks.filter((x) => x.group === key && !x.gone).map((x, k) => ({
      pid: x.pid, start: x.start, name: x.name, cmd: x.cmd, user: x.user, cpu: x.paused ? 0 : +w(x.base, k + x.pid % 5).toFixed(1),
      rss: x.rss, uptime: x.upMin * 60 + (t - boot - 6 * 3600), repo: x.repo, group: key, paused: !!x.paused, actions: [...x.actions],
    })),
  })).filter((g) => g.tasks.length || g.key === 'system');
  return {
    host: {
      cpu_per_core: cores, load: [1.42 + Math.sin(t / 30) * 0.3, 1.1, 0.96],
      ram: { total: 14.6 * 1073741824, used: (8.9 + Math.sin(t / 40) * 0.3) * 1073741824 }, swap: { total: 2 * 1073741824, used: 0.31 * 1073741824 },
      disk_io: { read_bps: 220000 + Math.random() * 90000, write_bps: 540000 + Math.random() * 200000 }, temp: 54 + Math.round(Math.sin(t / 20) * 3),
      battery: { percent: 78, status: 'Discharging' }, net: { rx_bps: 41000 + Math.random() * 30000, tx_bps: 9000 + Math.random() * 6000 },
    },
    groups, protected_count: 214,
  };
}
export function demoAct({ pid, start, action }) {
  const x = demoTasks.find((k) => k.pid === pid && Math.abs(k.start - start) < 0.01 && !k.gone);
  if (!x) return { ok: false, reason: 'Process is gone or its start time changed — nothing was done.' };
  if (!x.actions.includes(action)) return { ok: false, reason: `“${action}” is not allowed for this task.` };
  if (action === 'pause') { x.paused = true; x.actions = ['resume', 'stop']; return { ok: true, reason: 'Paused (SIGSTOP).' }; }
  if (action === 'resume') { x.paused = false; x.actions = ['pause', 'stop']; return { ok: true, reason: 'Resumed (SIGCONT).' }; }
  if (action === 'stop' && failOnce.has(pid)) { failOnce.delete(pid); x.actions = ['stop', 'force_stop']; return { ok: false, reason: 'Still running 10 s after SIGTERM — force stop is now offered.' }; }
  x.gone = true; return { ok: true, reason: action === 'force_stop' ? 'Force-stopped (SIGKILL).' : 'Stopped gracefully (SIGTERM).' };
}
export const demoSuggestion = () => ({
  id: 'demo-sug-1', source: 'alex', level: 'suggest', text: 'The Celery worker for acme-api is using 2.1 GB of RAM. Stop it?',
  actions: [{ id: 'stop', label: 'Stop it', requires_tap: true, pid: 41388, start: demoTasks.find((k) => k.pid === 41388).start, action: 'stop' }],
});

/* ---------- compact Home widget ---------- */
export default {
  id: 'system', title: 'System', aliases: ['system', 'control', 'load', 'cpu', 'tasks'], layout: { x: 9, y: 8, w: 3, h: 4 },
  mount(body, ctx) {
    let timer = null, live = false, fails = 0;
    const draw = (s) => {
      const h = normHost(s.host || {}); const tasks = (s.groups || []).flatMap((g) => g.tasks || []).map(normTask).sort((a, b) => b.cpu - a.cpu).slice(0, 3);
      const cpu = avg(h.cores); const ramP = h.ram.pct ?? 0;
      body.innerHTML = `<div class="row" style="align-items:flex-end;gap:16px"><div><div class="big" style="font-size:40px">${Math.round(cpu)}<span class="muted" style="font-size:18px">%</span></div><div class="muted small">CPU · load ${h.load[0] != null ? h.load[0].toFixed(2) : '–'}</div></div>
        <div class="cores" style="flex:1" aria-hidden="true">${h.cores.map((c) => `<i style="height:${Math.max(6, c)}%"></i>`).join('')}</div></div>
        <div class="kv" style="margin-top:14px"><span class="muted">RAM</span><div class="bar ${tone(ramP)}"><i style="width:${ramP.toFixed(0)}%"></i></div><span>${fmtBytes(h.ram.used)}</span>
        ${h.temp != null ? `<span class="muted">Temp</span><span></span><span>${h.temp}°C</span>` : ''}${h.battery ? `<span class="muted">Battery</span><span></span><span>${Math.round(h.battery.pct)}%${h.battery.charging ? ' ⚡' : ''}</span>` : ''}</div>
        <ul class="list small" style="margin-top:10px">${tasks.map((t) => `<li class="row"><span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${ctx.esc(t.name)}</span><span class="muted">${t.cpu.toFixed(1)}% · ${fmtBytes(t.rss)}</span></li>`).join('')}</ul>
        <a class="btn" href="${ctx.controlHref()}" style="display:inline-block;margin-top:6px;text-decoration:none">Open Control Room →</a>`;
    };
    const tick = async () => {
      clearTimeout(timer); if (!live) return;
      try { draw(await ctx.api('/api/sys')); fails = 0; } catch (e) {
        if (++fails === 1) body.innerHTML = `<div class="off"><b>Control Room not reachable</b><span>${ctx.esc(e.message)} — the Face server serves <code>/api/sys</code> once the system monitor is installed.</span></div>`;
      }
      timer = setTimeout(tick, document.hidden ? 10000 : 2000);
    };
    body.innerHTML = '<div class="wait">Reading the system…</div>';
    document.addEventListener('visibilitychange', () => { if (live && !document.hidden) tick(); });
    return { show() { live = true; tick(); }, hide() { live = false; clearTimeout(timer); }, update() {} };
  },
};
