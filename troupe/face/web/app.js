// troupe face — app shell: top bar, session rail, stage tabs, court panel, drawers, dialogs; wires chat, flow, orb.
import { api, connect, on, DEMO } from './api.js';
import { Chat, esc } from './chat.js';
import { Board, fmtTok } from './flow.js';
import { Orb } from './orb.js';

const $ = (id) => document.getElementById(id);
const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { /* storage blocked */ } return null; };
const MODES = ['manual', 'acceptEdits', 'plan', 'auto', 'dontAsk', 'bypassPermissions'];
const MODELS = { claude: ['sonnet', 'opus', 'haiku'] };
const S = { sessions: [], court: { ledgers: {}, ratings: [], morale: {}, roster: [], feed: [], alerts: [], gates: { decrees: {}, treasury: 'unavailable' } },
  chats: [], cur: null, ai: 'claude', mode: 'manual', pending: new Set(), workers: 0, busy: false, lastDelta: 0, bigStep: new Set() };
const ago = (ts) => { const s = (Date.now() - Date.parse(ts)) / 1000; if (!ts || Number.isNaN(s)) return ''; return s < 60 ? 'now' : s < 3600 ? `${Math.floor(s / 60)}m` : s < 86400 ? `${Math.floor(s / 3600)}h` : `${Math.floor(s / 86400)}d`; };
const clip = (t, n) => { t = String(t ?? ''); return t.length <= n ? t : t.slice(0, n - 1) + '…'; };

/* ---------- toasts ---------- */
function toast(text, tone = '', ms = 3200) {
  const t = document.createElement('div'); t.className = `toast${tone ? ' tone-' + tone : ''}`; t.textContent = text;
  $('toasts').appendChild(t);
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) t.animate([{ transform: 'translateY(16px) scale(.9)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 360, easing: 'cubic-bezier(.34,1.56,.64,1)' });
  setTimeout(() => { t.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 250 }).onfinish = () => t.remove(); }, ms);
}

let onReadT = null;
/* ---------- modules ---------- */
const chat = new Chat({
  api, toast, getCur: () => S.cur,
  onNeedChat: (text) => newChat(text),
  onBusy: (b) => { S.busy = b; orbBase(); },
  onTurnEnd: (text) => { orb.speak(text); refreshSpend(); },
  onWaiting: () => orbBase(),
  onForeign: (ev) => { const s = S.sessions.find((x) => x.id === ev.session); toast(`${s ? clip(s.title, 30) : 'A session'} is waiting on you`, 'tangerine', 5000); },
  onRetry: (text) => retryFrom(text),
  onRead: (text) => { const was = orb.say; orb.say = true; if (text) orb.speak(text); else orb.stopReading(); orb.say = was;
    clearInterval(onReadT); if (text) onReadT = setInterval(() => { if (window.speechSynthesis && !speechSynthesis.speaking) { clearInterval(onReadT); document.querySelectorAll('[data-act="read"][aria-pressed="true"]').forEach((b) => { b.setAttribute('aria-pressed', 'false'); if (b.dataset.label) b.innerHTML = b.dataset.label; }); } }, 600); }, // per-message "Read aloud" works even when auto read-aloud is off
  onMic: () => { orb.toggle(); $('btn-mic').classList.toggle('on', orb.talking); },
});
const board = new Board({ api, sessionTitle: (id) => (S.sessions.find((s) => s.id === id) || {}).title || id, onWorkers: (n) => { S.workers = n; orb.setWorkers(n); } });
const orb = new Orb($('orb'), {
  onTranscript: (text, final) => { chat.setText(text); if (final) $('btn-mic').classList.remove('on'); },
  onNote: (t) => { const n = $('orb-note'); n.textContent = t; n.hidden = false; clearTimeout(n._t); n._t = setTimeout(() => { n.hidden = true; }, 7000); },
});
function orbBase() {
  const speaking = Date.now() - S.lastDelta < 700;
  orb.setBase(S.pending.size ? 'waiting' : speaking ? 'speaking' : S.busy ? 'thinking' : 'idle');
}
setInterval(orbBase, 400);

/* ---------- top bar ---------- */
function setAI(ai) {
  S.ai = 'claude'; store('troupe.ai', S.ai);
  const label = $('active-ai-label');
  const codex = S.cur && S.cur.source === 'codex';
  label.textContent = codex ? (S.cur.chat_id ? 'Codex · existing session' : 'Codex history') : 'Claude';
  label.title = codex ? (S.cur.chat_id ? 'Existing Codex chat: sending may incur charges' : 'Read-only Codex history') : 'New chats use Claude';
  fillModels();
}
async function fillModels() {
  let list = MODELS[S.ai] || [];
  if (S.cur && S.cur.chat_id) { try { const c = await api(`/api/chat/${encodeURIComponent(S.cur.chat_id)}/commands`); if (c && c.models && c.models.length) list = c.models; } catch (e) { /* keep defaults */ } }
  const sel = $('sel-model'); const v = sel.value;
  sel.innerHTML = '<option value="">default</option>' + list.map((m) => `<option>${esc(typeof m === 'string' ? m : m.id || m.name)}</option>`).join('');
  sel.value = [...sel.options].some((o) => o.value === v) ? v : '';
}
async function setOption(key, value) {
  if (!S.cur || !S.cur.chat_id) return;
  try { await api(`/api/chat/${encodeURIComponent(S.cur.chat_id)}/option`, { method: 'POST', body: { key, value } }); toast(`${key} → ${value || 'default'} (chat restarts with --resume)`, 'violet'); }
  catch (e) { toast(`Could not set ${key}: ${e.message}`, 'cherry'); }
}
function setMode(m, send = true) {
  S.mode = m; $('mode-label').textContent = m; $('mode-pill').dataset.mode = m;
  $('mode-menu').querySelectorAll('[data-mode]').forEach((b) => b.setAttribute('aria-checked', String(b.dataset.mode === m)));
  if (send) setOption('mode', m);
}
function confirmBypass() {
  return new Promise((res) => { const d = $('dlg-bypass'); d.returnValue = ''; d.onclose = () => res(d.returnValue === 'ok'); d.showModal(); });
}
function openMenu(menu, anchor) {
  closeMenus(); menu.hidden = false;
  const r = anchor.getBoundingClientRect(); const w = menu.offsetWidth, h = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.left)) + 'px';
  menu.style.top = (r.bottom + h + 8 > innerHeight ? Math.max(8, r.top - h - 8) : r.bottom + 8) + 'px';
  anchor.setAttribute('aria-expanded', 'true'); menu._anchor = anchor;
  (menu.querySelector('[aria-checked="true"]') || menu.querySelector('button'))?.focus();
}
function closeMenus() { document.querySelectorAll('.menu').forEach((m) => { if (!m.hidden) { m.hidden = true; m._anchor?.setAttribute('aria-expanded', 'false'); } }); }

function bindTopbar() {
  $('sel-model').addEventListener('change', (e) => setOption('model', e.target.value));
  $('sel-effort').addEventListener('change', (e) => setOption('effort', e.target.value));
  $('mode-pill').addEventListener('click', (e) => { e.stopPropagation(); const m = $('mode-menu'); m.hidden ? openMenu(m, $('mode-pill')) : closeMenus(); });
  $('mode-menu').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-mode]'); if (!b) return; closeMenus();
    if (b.dataset.mode === 'bypassPermissions' && !(await confirmBypass())) return;
    setMode(b.dataset.mode);
  });
  $('btn-more').addEventListener('click', () => { const x = $('tb-extra'); x.classList.toggle('open'); $('btn-more').setAttribute('aria-expanded', String(x.classList.contains('open'))); });
  $('btn-theme').addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light'));
  $('btn-rail').addEventListener('click', () => openDrawer('rail'));
  $('btn-court').addEventListener('click', () => openDrawer('court'));
  $('scrim').addEventListener('click', closeDrawers);
  document.addEventListener('click', (e) => { if (!e.target.closest('.menu') && !e.target.closest('[aria-haspopup]') && !e.target.closest('.sess-act')) closeMenus(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { closeMenus(); closeDrawers(); if (!$('sheet').hidden) $('sheet').hidden = true; }
    if (e.key === 'k' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); openDrawer('rail'); $('rail-search').focus(); }
  });
  $('btn-say').addEventListener('click', () => { const on = $('btn-say').getAttribute('aria-pressed') !== 'true'; $('btn-say').setAttribute('aria-pressed', String(on)); orb.setSay(on); toast(on ? 'Replies will be read aloud' : 'Read-aloud off', on ? 'mint' : ''); });
}
function setTheme(t) {
  document.documentElement.dataset.theme = t; store('troupe.theme', t);
  $('btn-theme').innerHTML = t === 'light' ? '&#9728;' : '&#9789;';
}
function refreshSpend() {
  const s = S.cur && S.sessions.find((x) => x.id === S.cur.session);
  const n = s ? Number(s.spend) || 0 : S.sessions.filter((x) => x.live).reduce((a, x) => a + (Number(x.spend) || 0), 0);
  $('spend-num').textContent = fmtTok(n); $('spend-fill').style.width = Math.min(100, (n / 200000) * 100) + '%';
  $('spend').title = `${n.toLocaleString()} tokens ${s ? 'this session' : 'across live sessions'} (estimates)`;
  $('spend-alert').hidden = !S.bigStep.has(S.cur ? S.cur.session : '*') && !(S.bigStep.size && !S.cur);
}
function renderDecrees() {
  const g = S.court.gates || {}; const dec = g.decrees || {};
  const d = (S.cur && dec[S.cur.session]) || Object.values(dec)[0];
  // Real buttons: commit/push the open chat's repo after the user's tap + confirm. The colour shows today's decree.
  const chip = (label, act, v) => `<button type="button" class="chip decree ${v === undefined ? '' : v ? 'yes' : 'no'}" data-git="${act}" title="${label} the open chat's repo (decree today: ${v === undefined ? 'unknown' : v ? 'yes' : 'no'})">${label}</button>`;
  $('decrees').innerHTML = chip('⬆ Commit', 'commit', d && d.allow_commit) + chip('⇪ Push', 'push', d && d.allow_push);
  const yn = (v) => `<span class="yn ${v === undefined ? 'na' : v ? 'yes' : 'no'}">${v === undefined ? 'unknown' : v ? 'yes' : 'no'}</span>`;
  $('gates').innerHTML = `<li><span>Commit (decree)</span>${yn(d && d.allow_commit)}</li><li><span>Push (decree)</span>${yn(d && d.allow_push)}</li>`
    + `<li><span>Treasury</span><span class="yn na">${esc(g.treasury || 'unavailable')}</span></li>`
    + (S.court.roster_changed ? `<li><span>Worker logic changed</span><span class="yn na">${esc(ago(S.court.roster_changed))} ago</span></li>` : '');
}

/* ---------- drawers / tabs ---------- */
function openDrawer(id) {
  if (innerWidth >= 1280) return;
  closeDrawers(); $(id).classList.add('open'); $('scrim').hidden = false;
  if (innerWidth <= 760) markTab(id === 'rail' ? 'sessions' : 'court');
}
function closeDrawers() {
  const was = document.querySelector('.drawer.open');
  document.querySelectorAll('.drawer.open').forEach((d) => d.classList.remove('open')); $('scrim').hidden = true;
  if (was && innerWidth <= 760) markTab(document.body.dataset.view === 'flow' ? 'flow' : 'chat');
}
function markTab(p) { document.querySelectorAll('.tabbar button').forEach((b) => (b.dataset.pane === p ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current'))); }
function setView(v) {
  document.body.dataset.view = v; store('troupe.view', v);
  document.querySelectorAll('.stage-tabs [role="tab"]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.view === v)));
  if (v !== 'chat') requestAnimationFrame(() => board.render(true));
}
function bindTabs() {
  document.querySelectorAll('.stage-tabs [role="tab"]').forEach((b) => b.addEventListener('click', () => setView(b.dataset.view)));
  document.querySelectorAll('.tabbar button').forEach((b) => b.addEventListener('click', () => {
    const p = b.dataset.pane; document.body.dataset.pane = p;
    if (p === 'sessions') return openDrawer('rail');
    if (p === 'court') return openDrawer('court');
    closeDrawers(); setView(p); markTab(p);
  }));
}

/* ---------- sessions ---------- */
function mergeSessions(list) {
  const by = new Map(S.sessions.map((s) => [s.id, s]));
  for (const s of list || []) {
    const old = by.get(s.id) || {};
    const merged = { ...old, ...s };
    if (!s.title || s.title === s.id) merged.title = old.title && old.title !== old.id ? old.title : '';
    by.set(s.id, merged);
  }
  S.sessions = [...by.values()].sort((a, b) => String(b.updated || '').localeCompare(String(a.updated || '')));
}
let searchT = null;
async function loadSessions(q = '') {
  try { const list = await api(`/api/sessions?limit=200&q=${encodeURIComponent(q)}`); if (q) { renderRail(list); return; } mergeSessions(list); }
  catch (e) { /* the hub's own session list still renders */ }
  renderRail();
}
function sessTitle(s) {
  const t = s.title && s.title !== s.id ? s.title : (s.prompt || s.last_prompt || '');
  return t || `New session · ${String(s.id || '').slice(0, 8)}`;
}
function sessHTML(s) {
  const active = S.cur && S.cur.session === s.id;
  const meta = [s.source === 'codex' ? '<span class="src-codex">codex</span>' : '', esc(s.repo || (s.cwd || '').split('/').pop() || ''), s.branch ? '⑂' + esc(s.branch) : '', s.rc ? '<span class="rc" title="Remote Control on — open on your phone">RC</span>' : '', s.spend ? fmtTok(s.spend) : '', ago(s.updated)].filter(Boolean).join(' · ');
  return `<li class="sess${active ? ' active' : ''}" data-id="${esc(s.id)}" tabindex="0"><span class="sess-dot" data-state="${esc(s.state || 'idle')}" title="${esc(s.state || 'idle')}"></span><span class="sess-title">${esc(sessTitle(s))}</span><button type="button" class="sess-act" aria-label="Actions for ${esc(sessTitle(s))}" aria-haspopup="menu">⋯</button><span class="sess-meta">${meta}</span></li>`;
}
let railT = null;
function renderRail(list) {
  if (!list) { clearTimeout(railT); railT = setTimeout(() => renderRail(S.sessions), 120); return; }
  const live = list.filter((s) => s.live), past = list.filter((s) => !s.live && s.source !== 'codex'), cx = list.filter((s) => !s.live && s.source === 'codex');
  const fill = (id, arr, empty) => { $(id).innerHTML = arr.length ? arr.slice(0, 150).map(sessHTML).join('') : `<li class="sess-empty">${empty}</li>`; };
  fill('live-list', live, 'Nothing running right now.'); fill('past-list', past, 'No past chats found.'); fill('codex-list', cx, 'No Codex threads.');
  $('live-count').textContent = String(live.length);
}
function sessMenu(s, anchor) {
  const m = $('sess-menu');
  const item = (act, label, sub, cls = '') => `<button role="menuitem" data-act="${act}" class="${cls}">${label}${sub ? `<small>${sub}</small>` : ''}</button>`;
  m.innerHTML = item('open', 'Open (read-only)', 'view the whole transcript')
    + (s.source === 'codex' ? '' : item('continue', 'Continue here', 'same chat, same history (forks only if another program is running it right now)')
    + item('fork', 'Fork', 'new branch of this chat')) + item('rename', 'Rename') + item('export', 'Export markdown')
    + (s.source === 'codex' ? '' : item('terminal', 'Open in terminal', `claude --resume ${esc(clip(s.id, 12))}`)
    + item('terminal_rc', 'Open in terminal with Remote Control', 'shows up on your phone')
    + item('stop', 'Stop', 'background sessions', 'danger')) + item('copy', 'Copy id');
  m._s = s; openMenu(m, anchor);
}
async function sessAction(s, act) {
  closeMenus();
  const call = (action, value) => api(`/api/sessions/${s.source || 'claude'}/${encodeURIComponent(s.id)}/action`, { method: 'POST', body: value === undefined ? { action } : { action, value } });
  try {
    if (act === 'open') return openSession(s);
    if (act === 'continue' || act === 'fork') return continueSession(s, act === 'fork');
    if (act === 'rename') { const v = await promptDlg('Rename chat', 'Title', s.title || ''); if (v) { await call('rename', v); s.title = v; renderRail(); toast('Renamed', 'mint'); } return; }
    if (act === 'export') {
      const r = await call('export'); const text = (r && (r.markdown || r.text)) || (typeof r === 'string' ? r : '');
      if (text) { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], { type: 'text/markdown' })); a.download = `${(s.title || s.id).replace(/[^\w.-]+/g, '_').slice(0, 60)}.md`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000); }
      else toast(r && r.path ? `Exported to ${r.path}` : 'Export started', 'mint'); return;
    }
    if (act === 'terminal') { await call('open_terminal'); toast('Opening a terminal…', 'sky'); return; }
    if (act === 'terminal_rc') { await call('open_terminal_rc'); toast('Opening a terminal with --remote-control…', 'sky'); return; }
    if (act === 'stop') { await call('stop'); toast('Stop sent', 'tangerine'); return; }
    if (act === 'copy') { await navigator.clipboard.writeText(s.id); toast('Session id copied', 'mint'); }
  } catch (e) { toast(`${act} failed: ${e.message}`, 'cherry'); }
}
function chatFor(sessionId) { const c = (S.chats || []).find((x) => x.session === sessionId); return c ? c.chat_id : null; }
function setCur(cur) {
  S.cur = cur; chat.setReadOnly(!cur || (!cur.chat_id && !!cur.readOnly));
  $('btn-continue').hidden = !(cur && cur.session && chat.readOnly);
  setAI('claude');
  $('stage-title').textContent = cur ? `${cur.readOnly && !cur.chat_id ? '👁 ' : ''}${cur.title || cur.session || 'chat'}` : 'No chat open';
  renderRail(); renderLedger(); renderDecrees(); refreshSpend();
}
async function openSession(s) {
  closeDrawers(); chat.reset();
  setCur({ source: s.source || 'claude', session: s.id, chat_id: chatFor(s.id), readOnly: true, cwd: s.cwd, title: s.title });
  if (innerWidth <= 760) { setView('chat'); markTab('chat'); }
  try { const t = await api(`/api/sessions/${s.source || 'claude'}/${encodeURIComponent(s.id)}`);
    if (S.cur && S.cur.session === s.id && !S.cur.cwd && t.meta && t.meta.cwd) S.cur.cwd = t.meta.cwd; // Commit/Push need the folder
    await chat.loadTranscript(t.messages || [], t.meta); }
  catch (e) { chat.addSys(`Could not load transcript: ${e.message}`, 'err'); }
}
async function continueSession(s, fork) {
  if (s.source === 'codex') { toast('Codex is available only in already running sessions', 'cherry'); return; }
  const have = !fork && chatFor(s.id); // Face already runs this chat: reuse it, never start a second writer
  if (have) { await openSession(s); setCur({ source: s.source || 'claude', session: s.id, chat_id: have, readOnly: false, cwd: s.cwd, title: s.title || s.id }); chat.addSys('Already running here — continuing it', 'ok'); return; }
  try {
    // contract: a fork is the session's `fork` action → {chat_id}; plain continue is POST /api/chat.
    // If another program (a VS Code tab) runs the session, the server answers 409 open_elsewhere and the user chooses.
    const start = (on_busy) => api('/api/chat', { method: 'POST', body: { ai: s.source || 'claude', cwd: s.cwd || '', resume: s.id, on_busy, model: $('sel-model').value || undefined, mode: S.mode, effort: $('sel-effort').value || undefined } });
    let r;
    if (fork) r = await api(`/api/sessions/${s.source || 'claude'}/${encodeURIComponent(s.id)}/action`, { method: 'POST', body: { action: 'fork' } });
    else {
      try { r = await start(); } catch (e) {
        if (e.message !== 'open_elsewhere') throw e;
        if (confirm('This chat is still open in another program (a VS Code tab or terminal).\n\nOK = continue the SAME session here (close that tab first so only one writes).\nCancel = more options.')) r = await start('same');
        else if (confirm('Fork it instead? A fork is a new branch; the original stays as it is.')) { r = await start('fork'); }
        else return;
      }
    }
    if (r.reused) { const have2 = r.chat_id; await openSession(s); setCur({ source: s.source || 'claude', session: s.id, chat_id: have2, readOnly: false, cwd: r.cwd || s.cwd, title: s.title || s.id }); if (!S.chats.some((c) => c.chat_id === have2)) S.chats.push({ chat_id: have2, session: s.id, ai: s.source }); chat.addSys('Already running here — continuing it', 'ok'); syncAsks(); return; }
    if (r.forked) fork = true;
    if (!S.cur || S.cur.session !== s.id) await openSession(s);
    S.chats.push({ chat_id: r.chat_id, session: r.session || s.id, ai: s.source });
    setCur({ source: s.source || 'claude', session: r.session || s.id, chat_id: r.chat_id, readOnly: false, cwd: r.cwd || s.cwd, title: (fork ? '⑂ ' : '') + (s.title || s.id) });
    chat.addSys(fork ? 'Forked — new messages go to the fork' : 'Resumed here', 'ok');
  } catch (e) { toast(`Could not ${fork ? 'fork' : 'resume'}: ${e.message}`, 'cherry'); }
}
async function retryFrom(text) {
  if (S.cur && S.cur.source === 'codex') { toast('New Codex turns are disabled', 'cherry'); return; }
  if (S.cur && S.cur.chat_id && S.cur.session) await continueSession({ id: S.cur.session, source: S.cur.source, cwd: S.cur.cwd, title: S.cur.title }, true);
  chat.setText(text || '');
}

/* ---------- dialogs ---------- */
function promptDlg(title, label, value) {
  return new Promise((res) => {
    const d = $('dlg-prompt'); $('prompt-title').textContent = title; $('prompt-label').textContent = label; $('prompt-input').value = value || '';
    d.returnValue = ''; d.onclose = () => res(d.returnValue === 'ok' ? $('prompt-input').value.trim() : null); d.showModal(); $('prompt-input').select();
  });
}
let newChatWait = null;
function newChat(pendingText) {
  if (DEMO) { const c = S.chats[0]; if (c) { setCur({ source: 'claude', session: c.session, chat_id: c.chat_id, cwd: '~/demo', title: 'Demo chat' }); return Promise.resolve(S.cur); } }
  const d = $('dlg-new'); const f = $('new-form');
  const recent = S.sessions.find((s) => s.live && s.cwd) || S.sessions.find((s) => s.cwd);
  f.cwd.value = (S.cur && S.cur.cwd) || (recent && recent.cwd) || store('troupe.cwd') || '';
  f.model.value = S.cur && S.cur.source === 'codex' ? '' : $('sel-model').value || ''; f.mode.value = S.mode;
  f.querySelector(`input[name="ai"][value="${S.ai}"]`).checked = true;
  d.returnValue = ''; d.showModal(); f.cwd.focus();
  return new Promise((res) => { newChatWait = res; d._pending = pendingText; });
}
function bindDialogs() {
  const d = $('dlg-new');
  d.addEventListener('close', async () => {
    const res = newChatWait; newChatWait = null; const f = $('new-form');
    if (d.returnValue !== 'ok') { res && res(null); return; }
    let mode = f.mode.value;
    if (mode === 'bypassPermissions' && !(await confirmBypass())) mode = 'manual';
    const ai = f.querySelector('input[name="ai"]:checked').value; const cwd = f.cwd.value.trim();
    const body = { ai, cwd, model: f.model.value.trim() || undefined, mode, effort: $('sel-effort').value || undefined,
      add_dirs: f.add_dirs.value.split(',').map((x) => x.trim()).filter(Boolean) };
    try {
      const r = await api('/api/chat', { method: 'POST', body });
      chat.reset(); setAI(ai); setMode(mode, false);
      const actualCwd = r.cwd || cwd; store('troupe.cwd', actualCwd);
      S.chats.push({ chat_id: r.chat_id, session: r.session || r.chat_id, ai });
      setCur({ source: ai, session: r.session || r.chat_id, chat_id: r.chat_id, cwd: actualCwd, title: `New ${ai} chat · ${actualCwd.split('/').pop() || actualCwd}` });
      res && res(S.cur);
    } catch (e) { toast(`Could not start chat: ${e.message}`, 'cherry'); res && res(null); }
  });
  $('btn-new').addEventListener('click', () => { closeDrawers(); newChat(); });
}

/* ---------- court ---------- */
function curLedger() {
  const L = S.court.ledgers || {};
  if (S.cur && L[S.cur.session]) return L[S.cur.session].items || [];
  const latest = Object.values(L).sort((a, b) => String(b.updated || '').localeCompare(String(a.updated || '')))[0];
  return latest ? latest.items || [] : [];
}
function renderLedger() {
  const items = curLedger(); const done = items.filter((i) => i.state === 'done').length;
  $('ledger-count').textContent = `${done}/${items.length}`;
  const box = { done: '✓', waiting: '!', open: '', progress: '•' };
  $('ledger').innerHTML = items.length ? items.map((i) => `<li data-s="${esc(i.state)}"><span class="tick" data-s="${esc(i.state)}">${box[i.state] || ''}</span><b>${esc(i.id)}</b><span class="ltext">${esc(i.text)}${i.state === 'waiting' ? ' — <i>awaiting you</i>' : ''}</span>${i.evidence ? `<span class="ev">${esc(i.evidence)}</span>` : ''}</li>`).join('')
    : '<li class="empty-note">No ledger for this session yet.</li>';
}
const tone = (m) => { m = String(m || '').toLowerCase(); return m.includes('opus') ? 'tone-pink' : m.includes('haiku') ? 'tone-sky' : m.includes('codex') || m.includes('gpt') ? 'tone-mint' : 'tone-violet'; };
function renderWorkers() {
  const C = S.court; const scores = {};
  for (const r of C.ratings || []) (scores[r.worker] = scores[r.worker] || []).push(Number(r.score));
  const names = new Set([...(C.roster || []).map((w) => w.worker), ...Object.keys(C.morale || {})]);
  const rows = [...names].map((name) => {
    const w = (C.roster || []).find((x) => x.worker === name) || { worker: name };
    const mo = (C.morale || {})[name] || {}; const sc = scores[name] || [];
    const avg = sc.length ? (sc.reduce((a, b) => a + b, 0) / sc.length).toFixed(1) : '–';
    const init = name.split('_').slice(0, 2).map((x) => x[0]).join('');
    return `<li data-w="${esc(name)}" tabindex="0"><span class="wk-av ${tone(w.model)}">${esc(init)}</span><span class="wk-name">${esc(name)}</span>
<span class="wk-stats"><span class="avg" title="average rating">${avg}</span><span title="gold">🪙 ${esc(mo.gold ?? 0)}</span>${mo.lashes ? `<span class="lash" title="lashes">⚡ ${esc(mo.lashes)}</span>` : ''}</span>
<span class="wk-sub">${esc([w.tier, w.model, mo.emotion].filter(Boolean).join(' · ') || w.duty || '')}</span></li>`;
  });
  $('workers').innerHTML = rows.join('') || '<li class="empty-note">Roster not loaded.</li>';
  const rr = (C.ratings || []).slice(-30).reverse();
  $('ratings').querySelector('tbody').innerHTML = rr.length ? rr.map((r) => `<tr title="${esc(r.lesson || '')}"><td><b class="rt-name">${esc(r.worker).replace(/_/g, '_<wbr>')}</b><span class="rt-row"><i>claimed</i> ${esc(r.claimed || '—')}</span><span class="rt-row"><i>actually</i> ${esc(r.actually || '—')}</span>${r.lesson ? `<small class="rt-lesson">📘 ${esc(clip(r.lesson, 90))}</small>` : ''}</td><td class="num"><span class="rt-score${Number(r.score) >= 8 ? ' hi' : Number(r.score) < 6 ? ' lo' : ''}">${esc(r.score)}</span></td></tr>`).join('')
    : '<tr><td colspan="2" class="empty-note">No ratings yet.</td></tr>';
}
function renderFeed() {
  const f = (S.court.feed || []).slice(-40).reverse();
  $('feed').innerHTML = f.length ? f.map((m) => `<li class="${m.handback ? 'handback' : ''}"><span class="fh"><span>${esc(m.from || '?')}${m.to ? ' → ' + esc(m.to) : ''}${m.handback ? ' · hand-back' : ''}</span><span>${esc(ago(m.ts))}</span></span>${esc(clip(m.text, 300))}</li>`).join('')
    : '<li class="empty-note">Bus is quiet.</li>';
}
function renderRepos(list) {
  if (list) S.repos = list;
  $('repos').innerHTML = (S.repos || []).map((r) => `<span class="chip${r.dirty ? ' dirty' : ''}" title="${esc(r.summary || r.change || '')}">${esc(r.repo)}${r.branch ? ' ⑂' + esc(r.branch) : ''}${r.dirty ? ` · ${esc(r.dirty)} dirty` : ''}</span>`).join('') || '<span class="empty-note">No repos watched.</span>';
}
function renderAlerts() {
  let bar = $('alertbar');
  const list = (S.court.alerts || []).filter((a) => !a.dismissed && Date.now() - Date.parse(a.ts) < 3600e3);
  if (!list.length) { if (bar) bar.remove(); return; }
  if (!bar) { bar = document.createElement('div'); bar.id = 'alertbar'; bar.className = 'alertbar'; bar.setAttribute('role', 'alert'); $('banner').after(bar); }
  const a = list[list.length - 1];
  bar.innerHTML = `<b>⚠ Token watch</b><span>${esc(a.summary || a.reason)}</span>${list.length > 1 ? `<span class="count">+${list.length - 1}</span>` : ''}<button type="button" aria-label="Dismiss alert">✕</button>`;
  bar.querySelector('button').onclick = () => { list.forEach((x) => { x.dismissed = true; }); renderAlerts(); };
}
function renderCourt() { renderLedger(); renderWorkers(); renderFeed(); renderDecrees(); renderAlerts(); }
function workerSheet(name) {
  const rows = (S.court.ratings || []).filter((r) => r.worker === name).slice(-20).reverse(); const mo = (S.court.morale || {})[name] || {};
  const w = (S.court.roster || []).find((x) => x.worker === name) || {};
  $('sheet-title').textContent = name; $('sheet-sub').textContent = [w.tier, w.model, w.duty].filter(Boolean).join(' · ');
  $('sheet-body').innerHTML = `<div class="report-card"><h3>Morale</h3>🪙 gold ${esc(mo.gold ?? 0)} · ⚡ lashes ${esc(mo.lashes ?? 0)} · ${esc(mo.emotion || 'no emotion logged')}</div>`
    + (rows.length ? rows.map((r) => `<div class="bubble"><b>${esc(r.date || '')} · ${esc(r.order || '')} · score ${esc(r.score)}</b><br>Claimed: ${esc(r.claimed)}<br>Actually: ${esc(r.actually)}${r.lesson ? `<br>📘 <i>${esc(r.lesson)}</i>` : ''}</div>`).join('') : '<div class="sys-line">No ratings for this worker yet.</div>')
    + '<div class="sys-line">Lessons live in .troupe/lessons/ in each repo</div>';
  $('sheet').hidden = false;
}
function bindCourt() {
  $('workers').addEventListener('click', (e) => { const li = e.target.closest('li[data-w]'); if (li) workerSheet(li.dataset.w); });
  $('workers').addEventListener('keydown', (e) => { const li = e.target.closest('li[data-w]'); if (li && e.key === 'Enter') workerSheet(li.dataset.w); });
  $('bus-send').addEventListener('submit', async (e) => {
    e.preventDefault(); const body = $('bus-body').value.trim(); if (!body) return;
    try { await api('/api/bus', { method: 'POST', body: { sender: 'face', to: $('bus-to').value.trim() || 'all', body } }); $('bus-body').value = ''; }
    catch (err) { toast(`Bus send failed: ${err.message}`, 'cherry'); }
  });
}

/* ---------- live folding (mirrors hub.py / court.py so the panels move without refetching) ---------- */
function foldSession(ev) {
  const sid = ev.session; if (!sid) return; const d = ev.data || {};
  let s = S.sessions.find((x) => x.id === sid);
  if (!s) { s = { id: sid, source: ev.source === 'codex' ? 'codex' : 'claude', title: d.title || clip(ev.summary, 60) || sid, cwd: '', state: 'idle', spend: 0, rc: false, live: true }; S.sessions.unshift(s); }
  s.updated = ev.ts || s.updated; s.live = true;
  for (const k of ['cwd', 'branch', 'model', 'title']) if (d[k]) s[k] = d[k];
  if (d.rc) s.rc = true;
  if (typeof d.tokens === 'number') s.spend = (Number(s.spend) || 0) + d.tokens;
  const k = ev.kind;
  if (['order', 'worker_start', 'answer', 'approval_result', 'chat_delta'].includes(k)) s.state = 'working';
  else if (k === 'question' || k === 'approval_request') s.state = 'waiting';
  else if (k === 'turn_end') { s.state = d.error ? 'failed' : 'idle'; const u = d.usage || {}; if (typeof d.tokens !== 'number') s.spend = (Number(s.spend) || 0) + (u.input_tokens || 0) + (u.output_tokens || 0); }
  else if (k === 'session_update' && d.ended) s.state = 'done';
  if (d.chat_id && !S.chats.some((c) => c.chat_id === d.chat_id)) S.chats.push({ chat_id: d.chat_id, session: sid, ai: ev.source });
  if (d.chat_id && S.cur && S.cur.chat_id === d.chat_id && S.cur.session !== sid) S.cur.session = sid; // session id arrives after spawn
  renderRail(); if (S.cur && S.cur.session === sid) refreshSpend();
}
function foldCourt(ev) {
  const C = S.court; const d = ev.data || {}; const k = ev.kind;
  if (k === 'ledger_update' && ev.session) { (C.ledgers ||= {})[ev.session] = { items: d.items || [], updated: ev.ts }; renderLedger(); }
  else if (k === 'rating') { (C.ratings ||= []).push({ ...d, ts: ev.ts }); renderWorkers(); }
  else if (k === 'morale') {
    if (d.what === 'roster') C.roster = d.workers || [];
    else if (d.what === 'morale') C.morale = d.workers || {};
    else if (d.what === 'decree' && ev.session) (C.gates.decrees ||= {})[ev.session] = d.decree || {};
    else if (d.what === 'treasury') C.gates.treasury = d.status || 'unavailable';
    else if (d.worker) C.morale[d.worker] = { ...(C.morale[d.worker] || {}), ...d };
    renderWorkers(); renderDecrees();
  } else if (k === 'message') { (C.feed ||= []).push({ ts: ev.ts, from: (ev.worker || {}).name || d.sender || '', to: d.to || '', text: ev.summary || '' }); renderFeed(); }
  else if (k === 'worker_end' && d.text) { (C.feed ||= []).push({ ts: ev.ts, from: (ev.worker || {}).name || '', text: String(d.text).slice(0, 400), handback: true }); renderFeed(); }
  else if (k === 'alert') {
    (C.alerts ||= []).push({ ts: ev.ts, session: ev.session, summary: ev.summary, reason: d.reason || '' });
    if (/token|20k|step|loop/i.test(`${d.reason} ${ev.summary}`)) S.bigStep.add(ev.session || '*');
    renderAlerts(); refreshSpend();
  } else if (k === 'roster_change') { C.roster_changed = ev.ts; toast(`Worker logic changed: ${ev.summary || 'roster / agents updated'}`, 'violet', 5000); renderDecrees(); }
  else if (k === 'repo_change' && d.repo) { const list = (S.repos || []).filter((r) => r.repo !== d.repo); list.unshift({ ...d, ts: ev.ts, summary: ev.summary }); renderRepos(list); }
}
function foldPending(ev) {
  const id = String((ev.data || {}).id || '');
  if (ev.kind === 'approval_request' || ev.kind === 'question') S.pending.add(id);
  else if (ev.kind === 'approval_result' || ev.kind === 'answer') S.pending.delete(id);
  else return;
  orbBase();
}

/* ---------- boot ---------- */
async function loadState() {
  try {
    const st = await api('/api/state');
    S.court = { ...S.court, ...(st.court || {}) }; S.court.gates = { decrees: {}, treasury: 'unavailable', ...((st.court || {}).gates || {}) };
    S.chats = st.chats || []; mergeSessions(st.sessions || []);
    board.setFlows(st.flows || []); renderRepos(st.repos || []); renderCourt(); renderRail();
    return st;
  } catch (e) { toast(`Could not load state: ${e.message}`, 'cherry', 6000); return null; }
}
async function boot() {
  setTheme(document.documentElement.dataset.theme || 'dark');
  bindTopbar(); bindTabs(); bindDialogs(); bindCourt(); setAI(S.ai); setMode('manual', false);
  const want = new URLSearchParams(location.search).get('view') || store('troupe.view') || 'chat';
  setView(innerWidth <= 760 && want === 'split' ? 'chat' : ['chat', 'flow', 'split'].includes(want) ? want : 'chat');
  markTab(document.body.dataset.view === 'flow' ? 'flow' : 'chat');
  $('rail-search').addEventListener('input', (e) => { clearTimeout(searchT); searchT = setTimeout(() => loadSessions(e.target.value.trim()), 250); });
  for (const id of ['live-list', 'past-list', 'codex-list']) {
    $(id).addEventListener('click', (e) => {
      const li = e.target.closest('.sess[data-id]'); if (!li) return;
      const s = S.sessions.find((x) => x.id === li.dataset.id) || { id: li.dataset.id };
      if (e.target.closest('.sess-act')) { e.stopPropagation(); sessMenu(s, e.target.closest('.sess-act')); } else openSession(s);
    });
    $(id).addEventListener('keydown', (e) => { const li = e.target.closest('.sess[data-id]'); if (li && e.key === 'Enter' && e.target === li) li.click(); });
  }
  $('btn-continue').addEventListener('click', () => {
    const c = S.cur; if (!c || !c.session) return;
    const s = S.sessions.find((x) => x.id === c.session) || { id: c.session, source: c.source, cwd: c.cwd, title: c.title };
    continueSession(s, false);
  });
  $('sess-menu').addEventListener('click', (e) => { const b = e.target.closest('[data-act]'); if (b) sessAction($('sess-menu')._s, b.dataset.act); });

  on('*', (ev) => {
    if (ev.kind === 'face_reconnect') { loadState(); return; }
    if (ev.kind === 'chat_delta' && (ev.data || {}).part !== 'thinking') S.lastDelta = Date.now();
    foldSession(ev); foldCourt(ev); foldPending(ev); chat.handle(ev); board.handle(ev);
  });
  const st = await loadState();
  if (DEMO && st && S.chats[0]) {
    const c = S.chats[0]; const s = S.sessions.find((x) => x.id === c.session) || {};
    setCur({ source: 'claude', session: c.session, chat_id: c.chat_id, cwd: s.cwd || '~/demo', title: s.title || 'Demo chat' });
  }
  loadSessions(); connect();
  setInterval(() => { if (!document.hidden) renderRail(); }, 30000);
  $('wait-chip').addEventListener('click', openWaiting);
  $('decrees').addEventListener('click', (e) => { const b = e.target.closest('[data-git]'); if (b) gitDialog(b.dataset.git); });
  const stepsBtn = $('btn-steps'); const paintSteps = () => { stepsBtn.setAttribute('aria-pressed', String(chat.showSteps)); stepsBtn.textContent = chat.showSteps ? '⚙ Steps shown' : '⚙ Steps hidden'; };
  paintSteps(); stepsBtn.addEventListener('click', () => { chat.setShowSteps(!chat.showSteps); paintSteps(); });
  setupReadSelection();
  if (!DEMO) { syncAsks(); setInterval(syncAsks, 3000); document.addEventListener('visibilitychange', () => { if (!document.hidden) syncAsks(); }); }
}
/* A chat blocks until the user taps Allow/Deny. The card used to exist only if its chat was on screen at that moment,
   so a request that arrived while he looked at another chat was lost and the chat looked stuck. Now the server's list of
   pending requests is the truth: draw the card for the open chat, and show a header chip for the others. */
/* Which running Face chat does a pending request belong to? chat_id first (always set since the env fix), then the
   session id, then — for an old request with neither — the only chat Face is running. */
function chatOfAsk(a, live) {
  const chats = live || S.chats || [];
  return chats.find((c) => a.chat_id && c.chat_id === a.chat_id) || chats.find((c) => a.session && c.session === a.session)
    || (!a.chat_id && !a.session && chats.length === 1 ? chats[0] : null);
}
async function openWaiting() {
  try {
    const r = await api('/api/approvals/pending'); const list = (r && r.pending) || [];
    const st = await api('/api/state'); S.chats = st.chats || S.chats;
    const a = list.find((x) => { const c = chatOfAsk(x); return !(S.cur && c && S.cur.chat_id === c.chat_id); }) || list[0];
    if (!a) { $('wait-chip').hidden = true; return; }
    const c = chatOfAsk(a);
    if (!c) { // nothing to open: show the card right here so it can still be answered
      if (a.req_kind === 'question') chat.questionCard(a); else chat.approvalCard(a);
      toast('Request from a chat that is not open here — answer it below', 'tangerine'); return;
    }
    const s = S.sessions.find((x) => x.id === c.session) || { id: c.session, source: c.ai || 'claude', title: c.session };
    await openSession(s);
    setCur({ ...S.cur, chat_id: c.chat_id, readOnly: false });
    if (a.req_kind === 'question') chat.questionCard(a); else chat.approvalCard(a);
    syncAsks();
  } catch (e) { toast(`Could not open the waiting chat: ${e.message}`, 'cherry'); }
}
/* ---------- Commit / Push (user's tap, then a confirm dialog that shows exactly what will happen) ---------- */
async function gitDialog(kind, repoPath) {
  let cwd = repoPath || (S.cur && S.cur.cwd);
  if (!cwd) cwd = await promptDlg(kind === 'commit' ? 'Commit' : 'Push', 'Repo folder (a loose path is fine)', store('troupe.cwd') || '');
  if (!cwd) return;
  { const dl = $('dlg-git'); $('git-title').textContent = kind === 'commit' ? 'Commit' : 'Push'; $('git-info').textContent = 'Loading git status…';
    $('git-files').innerHTML = ''; $('git-msg-wrap').hidden = true; $('git-out').hidden = true; $('git-go').hidden = true; if (!dl.open) dl.showModal(); }
  let st; try { st = await api(`/api/git/status?cwd=${encodeURIComponent(cwd)}`); } catch (e) { $('git-info').textContent = `Git: ${e.message}`; toast(`Git: ${e.message}`, 'cherry'); return; }
  const d = $('dlg-git'); const out = $('git-out'); out.hidden = true; out.textContent = '';
  const go = $('git-go'); go.disabled = false;
  if (st.kind === 'folder') { // the chat runs in a workspace that holds several repos: pick one
    $('git-title').textContent = `${kind === 'commit' ? 'Commit' : 'Push'}: which repo in ${st.name}?`;
    $('git-info').textContent = 'This folder holds several repos. Pick one:'; $('git-msg-wrap').hidden = true;
    $('git-files').innerHTML = st.repos.map((r) => `<button type="button" class="btn git-pick" data-path="${esc(r.path)}"><b>${esc(r.name)}</b> · ${esc(r.branch)} · ${r.changed} changed${r.ahead ? ` · ${r.ahead} ahead` : ''}</button>`).join('');
    $('git-files').onclick = (e) => { const b = e.target.closest('.git-pick'); if (b) gitDialog(kind, b.dataset.path); };
    go.hidden = true; if (!d.open) d.showModal(); return;
  }
  go.hidden = false; $('git-files').onclick = null;
  $('git-title').textContent = kind === 'commit' ? `Commit in ${st.name}` : `Push ${st.name}`;
  $('git-info').innerHTML = `Branch <b>${esc(st.branch)}</b>${st.upstream ? ` → ${esc(st.upstream)}` : ''} · ${st.changed} changed · ${st.ahead} ahead · ${st.behind} behind`;
  $('git-msg-wrap').hidden = kind !== 'commit'; $('git-msg').value = '';
  const files = $('git-files'); files.innerHTML = '';
  if (kind === 'commit') {
    files.innerHTML = st.files.length ? st.files.map((f, i) => `<label class="git-file"><input type="checkbox" value="${esc(f)}" > <code>${esc(f)}</code></label>`).join('') : '<p class="muted">Nothing to commit.</p>';
    go.textContent = 'Commit selected'; go.disabled = !st.files.length;
  } else {
    const prot = (st.protected || []).includes(st.branch);
    files.innerHTML = prot ? `<p class="warn">'${esc(st.branch)}' is protected: push it from the terminal so the stage guard runs.</p>` : (st.ahead ? `<p>${st.ahead} commit(s) will be pushed:</p>` + st.commits.slice(0, st.ahead).map((c) => `<div><code>${esc(c.hash)}</code> ${esc(c.subject)}</div>`).join('') : '<p>No new commits ahead of the upstream (a new branch will be created if none exists).</p>');
    go.textContent = `Push ${st.branch}`; go.disabled = prot;
  }
  go.onclick = async () => {
    go.disabled = true;
    try {
      const body = { via: 'desk-tap', cwd: st.path || cwd };
      if (kind === 'commit') {
        body.files = [...files.querySelectorAll('input:checked')].map((x) => x.value); body.message = $('git-msg').value.trim();
        if (!body.files.length || !body.message) { toast('Pick files and write a message', 'tangerine'); go.disabled = false; return; }
      }
      const r = await api(`/api/git/${kind}`, { method: 'POST', body });
      out.hidden = false; out.textContent = r.output || 'done'; toast(kind === 'commit' ? 'Committed' : 'Pushed', 'mint');
    } catch (e) { out.hidden = false; out.textContent = e.message; toast(`${kind} failed`, 'cherry'); go.disabled = false; }
  };
  if (!d.open) d.showModal();
}
/* ---------- read only the text the user selected ---------- */
function setupReadSelection() {
  const btn = $('read-sel'); let sel = '';
  const hide = () => { btn.hidden = true; };
  document.addEventListener('mouseup', (e) => {
    if (e.target === btn) return;
    setTimeout(() => {
      const s = window.getSelection(); const text = s ? s.toString().trim() : '';
      if (!text || text.length < 2 || !$('chat-log').contains(s.anchorNode)) { hide(); return; }
      const r = s.getRangeAt(0).getBoundingClientRect(); sel = text;
      btn.style.top = `${Math.max(8, r.top - 44)}px`; btn.style.left = `${Math.min(innerWidth - 180, Math.max(8, r.left))}px`; btn.hidden = false;
    }, 0);
  });
  btn.addEventListener('mousedown', (e) => e.preventDefault()); // keep the selection
  btn.addEventListener('click', () => { hide(); const was = orb.say; orb.say = true; orb.speak(sel); orb.say = was; toast('Reading the selection — press Esc to stop', 'mint'); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && orb.speaking) orb.stopReading(); });
}
let asksBusy = false;
async function syncAsks() {
  if (asksBusy) return; asksBusy = true;
  try {
    const r = await api('/api/approvals/pending'); const list = (r && r.pending) || [];
    const cur = S.cur; let others = 0;
    for (const a of list) {
      const c = chatOfAsk(a);
      const mine = cur && ((cur.chat_id && (a.chat_id === cur.chat_id || (c && c.chat_id === cur.chat_id))) || (a.session && (a.session === cur.session || a.session === cur.chat_id)));
      if (mine) { if (a.req_kind === 'question') chat.questionCard(a); else chat.approvalCard(a); S.pending.add(a.session || a.chat_id || ''); } else others++;
    }
    $('wait-n').textContent = String(others); $('wait-chip').hidden = !others;
    // a chat the server no longer runs (Face restarted) must not look busy forever
    if (cur && cur.chat_id && chat.busy) {
      const st = await api('/api/state'); const live = (st.chats || []).some((c) => c.chat_id === cur.chat_id);
      if (!live) { chat.setBusy(false); chat.addSys('This chat stopped when Face restarted. Press “Continue here” to resume it.', 'err'); setCur({ ...cur, chat_id: null, readOnly: true }); }
    }
  } catch (e) { /* server restarting: try again next tick */ } finally { asksBusy = false; }
}
boot();
