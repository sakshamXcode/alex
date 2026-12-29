// troupe face — chat stage: safe streaming markdown, thinking bubbles, tool / diff / terminal
// cards, nested subagent cards, approval + question cards, composer with `/` palette, `@` files, attachments, queue.

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ESC[c]);
const clip = (t, n) => { t = String(t ?? ''); return t.length <= n ? t : t.slice(0, n - 1) + '…'; };

/* ---------- markdown: escape first, then a small block + inline grammar. No raw HTML ever reaches the DOM. ---------- */
function inline(raw) {
  const codes = [];
  let s = esc(raw).replace(/`([^`\n]+)`/g, (_, c) => `\u0000${codes.push(c) - 1}\u0000`);
  s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/__([^_\n]+)__/g, '<strong>$1</strong>')
    .replace(/(^|[^*\w])\*([^*\n]+)\*(?!\w)/g, '$1<em>$2</em>')
    .replace(/(^|[^_\w])_([^_\n]+)_(?!\w)/g, '$1<em>$2</em>')
    .replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[Number(i)]}</code>`);
}
const isTableSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l || '');
const cells = (l) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());

export function md(src) {
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n');
  const out = []; let para = []; let list = null;
  const flushP = () => { if (para.length) { out.push(`<p>${para.map(inline).join('<br>')}</p>`); para = []; } };
  const flushL = () => { if (list) { out.push(`<${list.t}>${list.items.map((i) => `<li>${inline(i)}</li>`).join('')}</${list.t}>`); list = null; } };
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    const fence = l.match(/^\s*(```|~~~)\s*([\w+#.-]*)/);
    if (fence) {
      flushP(); flushL(); const body = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[1]); i++) body.push(lines[i]);
      out.push(`<div class="codeblock"><div class="codeblock-head"><span>${esc(fence[2] || 'code')}</span><button type="button" data-copy>Copy</button></div><pre><code>${esc(body.join('\n'))}</code></pre></div>`);
      continue;
    }
    if (l.includes('|') && isTableSep(lines[i + 1])) {
      flushP(); flushL(); const head = cells(l); const rows = [];
      for (i += 2; i < lines.length && lines[i].includes('|') && lines[i].trim(); i++) rows.push(cells(lines[i]));
      i--;
      out.push(`<div class="tbl-wrap"><table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join('')}</tr></thead><tbody>${rows.map((r) => `<tr>${head.map((_, j) => `<td>${inline(r[j] || '')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`);
      continue;
    }
    let m;
    if ((m = l.match(/^(#{1,4})\s+(.*)$/))) { flushP(); flushL(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) { flushP(); flushL(); out.push('<hr>'); continue; }
    if ((m = l.match(/^\s*>\s?(.*)$/))) { flushP(); flushL(); out.push(`<blockquote>${inline(m[1])}</blockquote>`); continue; }
    if ((m = l.match(/^\s*([-*+]|\d+[.)])\s+(.*)$/))) {
      flushP(); const t = /\d/.test(m[1]) ? 'ol' : 'ul';
      if (!list || list.t !== t) { flushL(); list = { t, items: [] }; }
      list.items.push(m[2].replace(/^\[( |x|X|~)\]\s*/, (x, c) => (c === ' ' ? '☐ ' : c === '~' ? '◐ ' : '☑ ')));
      continue;
    }
    if (!l.trim()) { flushP(); flushL(); continue; }
    if (list && /^\s{2,}\S/.test(l)) { list.items[list.items.length - 1] += ' ' + l.trim(); continue; }
    flushL(); para.push(l);
  }
  flushP(); flushL();
  return out.join('');
}

/* ---------- tool cards ---------- */
const TOOL_ICON = { Bash: '›_', Read: '📖', Write: '✍', Edit: '✎', MultiEdit: '✎', Grep: '🔎', Glob: '🗂', WebFetch: '🌐', WebSearch: '🌐', Task: '🤖', Agent: '🤖', TodoWrite: '☑', NotebookEdit: '✎' };
const toolClass = (n) => (n === 'Bash' ? 't-bash' : /Edit|Write/.test(n) ? 't-edit' : /Read|Grep|Glob/.test(n) ? 't-read' : /Task|Agent/.test(n) ? 't-agent' : /Web/.test(n) ? 't-web' : '');
const asObj = (v) => { if (v && typeof v === 'object') return v; try { return JSON.parse(v); } catch { return {}; } };

function toolSummary(name, input) {
  const i = asObj(input);
  if (name === 'Bash') return i.command || i.description || '';
  if (/Task|Agent/.test(name)) return i.description || i.subagent_type || '';
  return i.file_path || i.path || i.pattern || i.url || i.query || (typeof input === 'string' ? input : JSON.stringify(input || ''));
}

function diffHTML(name, input) {
  const i = asObj(input); const lines = [];
  const add = (t, cls) => String(t ?? '').split('\n').slice(0, 300).forEach((l) => lines.push(`<div class="l ${cls}">${esc(l)}</div>`));
  if (name === 'Write') add(i.content, 'add');
  else if (name === 'MultiEdit') (i.edits || []).forEach((e) => { add(e.old_string, 'del'); add(e.new_string, 'add'); });
  else { add(i.old_string, 'del'); add(i.new_string, 'add'); }
  return `<div class="diff"><div class="diff-file">${esc(i.file_path || i.notebook_path || 'file')}</div>${lines.join('')}</div>`;
}

export class Chat {
  constructor({ api, toast, getCur, onNeedChat, onBusy = () => {}, onTurnEnd = () => {}, onWaiting = () => {}, onForeign = () => {}, onRetry = () => {}, onMic = () => {}, onRead = () => {} }) {
    Object.assign(this, { api, toast, getCur, onNeedChat, onBusy, onTurnEnd, onWaiting, onForeign, onRetry, onMic, onRead });
    try { this.showSteps = localStorage.getItem('troupe.steps') === '1'; } catch (e) { this.showSteps = false; }
    const $ = (id) => document.getElementById(id);
    this.el = { log: $('chat-log'), empty: $('chat-empty'), scroll: $('chat-scroll'), form: $('composer'), ta: $('composer-input'),
      pal: $('palette'), queue: $('queue'), attach: $('attach-row'), file: $('file-input'), send: $('btn-send'), stop: $('btn-stop'),
      drop: $('dropzone'), pins: $('pins'), hint: $('composer-hint'), pane: $('chat-pane') };
    this.reset();
    this.queue = []; this.atts = []; this.cmdCache = new Map(); this.pal = null; this.busy = false;
    this.bindComposer();
    this.el.log.addEventListener('click', (e) => this.onLogClick(e));
  }

  reset() {
    this._gen = (this._gen || 0) + 1; this._hist = false; this._into = null; this._meta = null;
    if (this._io) { this._io.disconnect(); this._io = null; }
    this.el.log.innerHTML = ''; this.el.pins.innerHTML = ''; this.el.pins.hidden = true;
    this.tools = new Map(); this.asks = new Map(); this.stream = { text: null, thinking: null }; this.lastClosed = ''; this._act = null;
    this.echo = []; this.lastText = ''; this.mid = 0; this.updateEmpty();
  }
  setReadOnly(ro) {
    this.readOnly = ro; this.el.ta.placeholder = ro ? 'Read-only view — press “Continue here” to chat' : 'Give an order…';
    const cont = document.getElementById('btn-continue'); if (cont) cont.hidden = !ro;
    this.el.form.classList.toggle('ro', !!ro);
  }
  updateEmpty() { this.el.empty.hidden = this.el.log.children.length > 0; }
  stick() { const s = this.el.scroll; return s.scrollHeight - s.scrollTop - s.clientHeight < 120; }
  toBottom(force) { const s = this.el.scroll; if (force || this._stick) s.scrollTop = s.scrollHeight; }
  activityBox() {
    const host = this._into || this.el.log;
    if (this._act && this._act.parentNode === host && host.lastElementChild === this._act) return this._act.querySelector('.act-body');
    const g = document.createElement('details'); g.className = 'activity'; g.open = this.showSteps;
    g.innerHTML = '<summary><span class="act-count">0 steps</span><span class="act-last"></span></summary><div class="act-body"></div>';
    g._n = 0; host.appendChild(g); this._act = g;
    return g.querySelector('.act-body');
  }
  noteStep(el) {
    const g = this._act; if (!g) return;
    g._n += 1; g.querySelector('.act-count').textContent = `⚙ ${g._n} step${g._n === 1 ? '' : 's'}`;
    const name = el._name || (el.classList.contains('thinking') ? 'thinking' : ''); if (name) g.querySelector('.act-last').textContent = ' · ' + name;
  }
  setShowSteps(on) {
    this.showSteps = !!on; try { localStorage.setItem('troupe.steps', on ? '1' : '0'); } catch (e) { /* private window */ }
    this.el.log.querySelectorAll('details.activity').forEach((g) => { g.open = this.showSteps; });
  }
  append(el, parent) {
    const step = !parent && (el.classList.contains('tool') || el.classList.contains('thinking'));
    if (step) { parent = this.activityBox(); this.noteStep(el); } else if (!parent && !el.classList.contains('activity')) this._act = null;
    if (this._hist) { (parent || this._into || this.el.log).appendChild(el); return el; }   // history batch: no layout reads, no animation
    this._stick = this.stick();
    (parent || this.el.log).appendChild(el); this.updateEmpty(); this.toBottom();
    if (!matchMedia('(prefers-reduced-motion: reduce)').matches) el.animate([{ transform: 'translateY(10px) scale(.97)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 320, easing: 'cubic-bezier(.34,1.56,.64,1)' });
    return el;
  }

  /* ---------- messages ---------- */
  msgEl(role, text, ts, extraCls = '') {
    const d = document.createElement('div');
    d.className = `msg msg-${role} ${extraCls}`; this._lastMsg = d; d.dataset.mid = String(++this.mid); d._raw = text || '';
    const time = ts ? new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    const lazy = this._hist && (text || '').length > 0;   // history: markdown is rendered when the bubble scrolls into view
    d.innerHTML = `<div class="bubble md">${lazy ? '' : md(text)}</div><div class="msg-meta"><span>${time}</span><span class="msg-actions"><button type="button" data-act="read">&#128266; Read aloud</button><button type="button" data-act="copy">Copy</button><button type="button" data-act="retry">Retry from here</button><button type="button" data-act="pin">Pin</button></span></div>`;
    if (lazy) { const b = d.querySelector('.bubble'); b.textContent = clip(text, 240); b.style.whiteSpace = 'pre-wrap'; d._lazyMd = true; this.observe(d); }
    return d;
  }
  addUser(text, atts, ts) {
    text = String(text || '').replace(/^\s*\[context:[^\]]*\]\s*/, ''); // ALEX's hidden local-facts prefix
    const d = this.msgEl('user', text + (atts && atts.length ? `\n\n📎 ${atts.map((a) => a.name).join(', ')}` : ''), ts || new Date().toISOString());
    this.append(d); if (!this._hist) this.toBottom(true); return d;
  }
  observe(el) {
    if (typeof IntersectionObserver === 'undefined') { this.fill(el); return; }
    if (!this._io) this._io = new IntersectionObserver((rows) => rows.forEach((r) => { if (r.isIntersecting) { this._io.unobserve(r.target); this.fill(r.target); } }), { root: this.el.scroll, rootMargin: '600px 0px' });
    this._io.observe(el);
  }
  fill(el) {
    if (!el._lazyMd) return; el._lazyMd = false;
    const b = el.querySelector('.bubble'); b.style.whiteSpace = ''; b.innerHTML = md(el._raw);
  }
  addSys(text, cls = '') { const d = document.createElement('div'); d.className = `sys-line ${cls}`; d.textContent = text; return this.append(d); }
  container(parent) {
    if (!parent) return null;
    const t = this.tools.get(parent); return t ? t.querySelector(':scope > .sub-children') : null;
  }
  streamText(text, ts, parent, codex) {
    if (parent) { const t = this.tools.get(parent); if (t) { const now = t.querySelector(':scope > .sub-now'); t._sub = (t._sub || '') + text; now.textContent = '▸ ' + clip(t._sub.split('\n').filter(Boolean).pop() || '', 160); } return; }
    let s = this.stream.text;
    if (!s) { const el = this.msgEl('assistant', '', ts, codex ? 'codex' : ''); el.querySelector('.bubble').classList.add('caret'); this.append(el); s = this.stream.text = { el, raw: '' }; }
    s.raw += text; this.schedule(s);
  }
  schedule(s) {
    if (s.pending) return; s.pending = true;
    requestAnimationFrame(() => { s.pending = false; this._stick = this.stick(); s.el.querySelector('.bubble').innerHTML = md(s.raw); s.el._raw = s.raw; this.toBottom(); });
  }
  streamThinking(text, ts) {
    let s = this.stream.thinking;
    if (!s) {
      const el = document.createElement('details'); el.className = 'thinking msg'; el.open = true;
      el.innerHTML = '<summary>Thinking…</summary><div class="think-body"></div>'; this.append(el);
      s = this.stream.thinking = { el, raw: '' };
    }
    s.raw += text; s.el.querySelector('.think-body').textContent = s.raw;
  }
  closeThinking(full) {
    const s = this.stream.thinking;
    if (s) { if (full) s.el.querySelector('.think-body').textContent = full; s.el.open = false; s.el.querySelector('summary').textContent = 'Thought'; this.stream.thinking = null; return; }
    if (full) { const el = document.createElement('details'); el.className = 'thinking msg'; el.innerHTML = '<summary>Thought</summary><div class="think-body"></div>'; el.querySelector('.think-body').textContent = full; this.append(el); }
  }
  closeText(full, ts, parent, codex) {
    if (parent) {
      const box = this.container(parent);
      if (box && full) { const d = this.msgEl('assistant', full, ts); this.append(d, box); }
      return;
    }
    const s = this.stream.text;
    if (s) { if (full) s.raw = full; const b = s.el.querySelector('.bubble'); b.classList.remove('caret'); b.innerHTML = md(s.raw); s.el._raw = s.raw; this.lastClosed = s.raw.trim(); this.lastText = s.raw; this.stream.text = null; return; }
    if (!full || full.trim() === this.lastClosed) return;
    this.append(this.msgEl('assistant', full, ts, codex ? 'codex' : '')); this.lastText = full; this.lastClosed = full.trim();
  }

  /* ---------- tools ---------- */
  toolStart(d, ts) {
    const id = d.tool_use_id || d.id || `t${++this.mid}`; const name = d.tool || d.name || 'tool';
    if (this.tools.has(id)) return;
    this.closeText(null, ts);
    const isAgent = /^(Task|Agent)$/.test(name); const input = asObj(d.input);
    const el = document.createElement('div');
    const lazy = this._hist && !isAgent;   // history: tool output/diff is built only when the card is opened
    el.className = `tool ${toolClass(name)}${isAgent ? ' sub' : ''}${!lazy && (name === 'Bash' || /Edit|Write/.test(name)) ? ' open' : ''}`;
    if (lazy) el._lazy = { output: '', failed: false };
    el.dataset.id = id; el._name = name; el._input = d.input;
    const title = isAgent ? (input.subagent_type || 'subagent') : name;
    el.innerHTML = `<div class="tool-head" role="button" tabindex="0" aria-expanded="${el.classList.contains('open')}"><span class="tool-icon">${TOOL_ICON[name] || '⚙'}</span><span class="tool-name">${esc(title)}</span><span class="tool-input">${esc(clip(toolSummary(name, d.input), 160))}</span><span class="status" data-s="running">running</span></div>`
      + (isAgent ? '<div class="sub-now">▸ starting…</div><div class="sub-children"></div>' : '')
      + `<div class="tool-body">${lazy ? '' : this.toolBody(name, d.input, '')}</div>`;
    this.tools.set(id, el);
    this.append(el, this.container(d.parent));
  }
  toolBody(name, input, output, failed) {
    const out = String(output ?? '');
    if (name === 'Bash') {
      const i = asObj(input);
      return `<div class="term-dots"><i></i><i></i><i></i></div><pre class="tool-out term"><span class="prompt">$</span> ${esc(i.command || '')}${out ? '\n' + esc(clip(out, 20000)) : ''}</pre>`;
    }
    if (/^(Edit|Write|MultiEdit|NotebookEdit)$/.test(name)) return diffHTML(name, input) + (failed && out ? `<pre class="tool-out">${esc(clip(out, 4000))}</pre>` : '');
    if (/^(Task|Agent)$/.test(name)) return out ? `<div class="sub-report md">${md(clip(out, 12000))}</div>` : '';
    const i = typeof input === 'string' ? input : JSON.stringify(input ?? '', null, 2);
    return `<pre class="tool-out">${esc(clip(i, 2000))}${out ? '\n─────\n' + esc(clip(out, 20000)) : ''}</pre>`;
  }
  toolResult(d) {
    const el = this.tools.get(d.tool_use_id); if (!el) return;
    const failed = d.state === 'failed'; const st = el.querySelector(':scope > .tool-head .status');
    st.dataset.s = failed ? 'failed' : 'done'; st.textContent = failed ? 'failed' : 'done';
    if (failed) { const g = el.closest('details.activity'); if (g && !g.classList.contains('has-fail')) { g.classList.add('has-fail'); g.querySelector('.act-count').insertAdjacentHTML('afterend', '<span class="act-fail">⚠ a step failed</span>'); } }
    if (el._lazy) { el._lazy = { output: d.output, failed, trunc: d.truncated, idx: d.i }; return; }
    el.querySelector(':scope > .tool-body').innerHTML = this.toolBody(el._name, el._input, d.output, failed);
    if (/^(Task|Agent)$/.test(el._name)) { el.classList.add('open'); const n = el.querySelector(':scope > .sub-now'); if (n) n.textContent = failed ? '▸ failed' : '▸ handed back'; }
    if (failed) el.classList.add('open');
  }

  /* ---------- approvals + questions ---------- */
  approvalCard(d) {
    if (this.asks.has(d.id)) return;
    this.closeText(null);
    const tool = d.tool || d.tool_name || 'tool'; const input = d.input ?? d.tool_input ?? {};
    if (tool === 'ExitPlanMode') { // the terminal's plan prompt: auto-accept edits / approve manually / keep planning
      const el = document.createElement('div'); el.className = 'ask tone-tangerine plan-ask'; el.dataset.req = d.id;
      el.innerHTML = `<h3>📋 Ready to code? Here is the plan</h3><div class="bubble md plan-body">${md(String(input.plan || ''))}</div>
<div class="ask-row act"><button type="button" class="btn go" data-dec="allow_accept_edits">Yes, auto-accept edits</button><button type="button" class="btn" data-dec="allow">Yes, manually approve edits</button><button type="button" class="btn no" data-dec="deny">No, keep planning</button></div>
<div class="ask-row reason" hidden><input placeholder="Tell Claude what to change in the plan" aria-label="Plan feedback"><button type="button" class="btn no" data-dec="deny-send">Keep planning</button></div>`;
      this.asks.set(d.id, el); this.append(el); this.onWaiting(1); return;
    }
    const el = document.createElement('div'); el.className = 'ask tone-tangerine'; el.dataset.req = d.id;
    el.innerHTML = `<h3>🔐 Allow ${esc(tool)}?</h3><div class="ask-input">${esc(clip(typeof input === 'string' ? input : JSON.stringify(input, null, 2), 3000))}</div>
<div class="ask-row act"><button type="button" class="btn go" data-dec="allow">Allow once</button><button type="button" class="btn" data-dec="allow_session">Allow for session</button><button type="button" class="btn no" data-dec="deny">Deny</button></div>
<div class="ask-row reason" hidden><input placeholder="Reason for the AI (optional)" aria-label="Deny reason"><button type="button" class="btn no" data-dec="deny-send">Send deny</button></div>`;
    this.asks.set(d.id, el); this.append(el); this.onWaiting(1);
  }
  questionCard(d) {
    if (this.asks.has(d.id)) return;
    this.closeText(null);
    const qs = d.questions || [];
    const el = document.createElement('div'); el.className = 'ask tone-lemon'; el.dataset.req = d.id; el.dataset.kind = 'q';
    el.innerHTML = `<h3>❓ ${qs.length > 1 ? 'Questions for you' : 'A question for you'}</h3>` + qs.map((q, qi) => `
<div class="q-block" data-q="${qi}" data-multi="${q.multiSelect ? 1 : 0}">${q.header ? `<div class="q-head">${esc(q.header)}${q.multiSelect ? ' · pick any' : ''}</div>` : ''}<div class="q-text">${esc(q.question)}</div>
<div class="q-opts">${(q.options || []).map((o, oi) => `<button type="button" class="q-opt" aria-pressed="false" data-oi="${oi}">${esc(o.label)}${o.description ? `<small>${esc(o.description)}</small>` : ''}</button>`).join('')}<button type="button" class="q-opt" aria-pressed="false" data-oi="other">Other…<small>type your own answer</small></button></div>
<input class="q-other" placeholder="Your answer" hidden aria-label="Other answer"></div>`).join('')
      + '<div class="ask-row"><button type="button" class="btn go" data-dec="answer">Send answer</button></div>';
    el._qs = qs; this.asks.set(d.id, el); this.append(el); this.onWaiting(1);
  }
  resolveAsk(d, kind) {
    const el = this.asks.get(String(d.id)); if (!el || el.classList.contains('resolved')) return;
    el.classList.add('resolved');
    el.querySelectorAll('button, input').forEach((b) => { b.disabled = true; });
    const v = document.createElement('div'); v.className = 'verdict';
    if (kind === 'approval_result') v.textContent = d.decision === 'deny' ? `✗ Denied${d.reason ? ' — ' + d.reason : ''}` : d.decision === 'allow_session' ? '✓ Allowed for this session' : '✓ Allowed once';
    else v.textContent = '✓ Answered: ' + Object.values(d.answers || {}).join(' · ');
    el.appendChild(v); this.onWaiting(-1);
  }
  async decide(el, dec) {
    const id = el.dataset.req;
    if (dec === 'deny') { el.querySelector('.reason').hidden = false; el.querySelector('.reason input').focus(); return; }
    const body = dec === 'deny-send' ? { decision: 'deny', reason: el.querySelector('.reason input').value.trim() } : { decision: dec };
    try { el.classList.add('sending'); await this.api(`/api/approvals/${encodeURIComponent(id)}`, { method: 'POST', body }); }
    catch (e) { this.toast(`Could not send decision: ${e.message}`, 'cherry'); }
    el.classList.remove('sending');
  }
  async answer(el) {
    const answers = {};
    el.querySelectorAll('.q-block').forEach((b) => {
      const q = el._qs[Number(b.dataset.q)]; const picks = [];
      b.querySelectorAll('.q-opt[aria-pressed="true"]').forEach((o) => {
        if (o.dataset.oi === 'other') { const t = b.querySelector('.q-other').value.trim(); if (t) picks.push(t); }
        else picks.push(q.options[Number(o.dataset.oi)].label);
      });
      if (picks.length) answers[q.question] = picks.join(', ');
    });
    if (!Object.keys(answers).length) { this.toast('Pick an answer first', 'lemon'); return; }
    try { await this.api(`/api/questions/${encodeURIComponent(el.dataset.req)}`, { method: 'POST', body: { answers } }); }
    catch (e) { this.toast(`Could not send answer: ${e.message}`, 'cherry'); }
  }

  onLogClick(e) {
    const t = e.target;
    const copy = t.closest('[data-copy]');
    if (copy) { navigator.clipboard?.writeText(copy.closest('.codeblock').querySelector('code').textContent).then(() => { copy.textContent = 'Copied!'; setTimeout(() => { copy.textContent = 'Copy'; }, 1200); }, () => {}); return; }
    const head = t.closest('.tool-head');
    if (head) { const tool = head.parentElement; tool.classList.toggle('open'); this.openTool(tool); head.setAttribute('aria-expanded', tool.classList.contains('open')); return; }
    const more = t.closest('.load-earlier');
    if (more) { this.loadEarlier(more); return; }
    const exp = t.closest('[data-expand]');
    if (exp) { this.expandMsg(exp); return; }
    const dec = t.closest('[data-dec]');
    if (dec && !dec.disabled) { const el = dec.closest('.ask'); if (dec.dataset.dec === 'answer') this.answer(el); else this.decide(el, dec.dataset.dec); return; }
    const opt = t.closest('.q-opt');
    if (opt && !opt.disabled) {
      const b = opt.closest('.q-block'); const multi = b.dataset.multi === '1'; const on = opt.getAttribute('aria-pressed') !== 'true';
      if (!multi) b.querySelectorAll('.q-opt').forEach((o) => o.setAttribute('aria-pressed', 'false'));
      opt.setAttribute('aria-pressed', String(on));
      const other = b.querySelector('.q-other'); other.hidden = b.querySelector('.q-opt[data-oi="other"]').getAttribute('aria-pressed') !== 'true';
      if (!other.hidden) other.focus();
      return;
    }
    const act = t.closest('[data-act]');
    if (act) {
      const m = act.closest('.msg'); const raw = m._raw || m.querySelector('.bubble').textContent;
      const flash = (label, ms = 1600) => { const was = act.dataset.label || (act.dataset.label = act.innerHTML); act.innerHTML = label; clearTimeout(act._ft); act._ft = setTimeout(() => { act.innerHTML = was; }, ms); }; // visible feedback ON the button
      if (act.dataset.act === 'copy') navigator.clipboard?.writeText(raw).then(() => { flash('&#10003; Copied'); this.toast('Copied', 'mint'); }, () => { flash('Copy blocked'); });
      else if (act.dataset.act === 'pin') { this.pin(m); flash(m.classList.contains('pinned') ? '&#128204; Pinned' : 'Unpinned'); }
      else if (act.dataset.act === 'read') {
        const on = act.getAttribute('aria-pressed') === 'true'; this.onRead && this.onRead(on ? '' : raw);
        this.el.log.querySelectorAll('[data-act="read"]').forEach((b) => { b.setAttribute('aria-pressed', 'false'); if (b.dataset.label) b.innerHTML = b.dataset.label; });
        if (!on) { act.dataset.label = act.dataset.label || act.innerHTML; act.setAttribute('aria-pressed', 'true'); act.innerHTML = '&#9209; Stop reading'; }
      }
      else if (act.dataset.act === 'retry') {
        let u = m; while (u && !u.classList.contains('msg-user')) u = u.previousElementSibling;
        flash('&#9095; Forking…', 2500); this.onRetry(u ? u._raw : raw);
      }
    }
  }
  pin(m) {
    m.classList.toggle('pinned');
    const id = m.dataset.mid; const ex = this.el.pins.querySelector(`[data-mid="${id}"]`);
    if (ex) ex.remove();
    else {
      const c = document.createElement('button'); c.type = 'button'; c.className = 'chip'; c.dataset.mid = id; c.textContent = '📌 ' + clip(m._raw.replace(/\s+/g, ' '), 40);
      c.addEventListener('click', () => m.scrollIntoView({ behavior: 'smooth', block: 'center' }));
      this.el.pins.appendChild(c);
    }
    this.el.pins.hidden = !this.el.pins.children.length;
  }

  /* ---------- events ---------- */
  matches(ev) {
    const cur = this.getCur(); if (!cur) return false; const d = ev.data || {};
    return (cur.chat_id && d.chat_id === cur.chat_id) || (ev.session && (ev.session === cur.session || ev.session === cur.chat_id));
  }
  handle(ev) {
    const d = ev.data || {}; const k = ev.kind;
    if (!this.matches(ev)) {
      if (k === 'approval_request' || k === 'question') this.onForeign(ev);
      return;
    }
    const codex = ev.source === 'codex';
    if (k === 'chat_delta') { if (d.part === 'thinking') this.streamThinking(d.text || '', ev.ts); else { if (!d.parent) this.closeThinking(); this.streamText(d.text || '', ev.ts, d.parent, codex); } }
    else if (k === 'chat_message') {
      if (d.role === 'user') { const i = this.echo.indexOf(d.text); if (i >= 0) this.echo.splice(i, 1); else this.addUser(d.text || '', null, ev.ts); }
      else if (d.part === 'thinking') this.closeThinking(d.text);
      else { this.closeThinking(); this.closeText(d.text, ev.ts, d.parent, codex); }
    } else if (k === 'tool') { if (d.tool || d.name) this.toolStart(d, ev.ts); else this.toolResult(d); }
    else if (k === 'approval_request') this.approvalCard(d);
    else if (k === 'question') this.questionCard(d);
    else if (k === 'approval_result' || k === 'answer') this.resolveAsk(d, k);
    else if (k === 'turn_end') {
      this.closeThinking(); this.closeText(null);
      const u = d.usage || {}; const tok = (u.input_tokens || 0) + (u.output_tokens || 0) || d.tokens || 0;
      const bits = [d.is_error || d.error ? '⚠ turn ended with an issue' : '✓ turn done', tok ? `${tok.toLocaleString()} tok` : '', d.duration_ms ? `${(d.duration_ms / 1000).toFixed(1)}s` : '', d.cost_usd ? `$${Number(d.cost_usd).toFixed(3)}` : ''].filter(Boolean);
      this.addSys(bits.join(' · '), d.is_error || d.error ? 'err' : '');
      this.setBusy(false); this.onTurnEnd(this.lastText); this.flushQueue();
    } else if (k === 'error') this.addSys('⚠ ' + (ev.summary || d.error || 'error'), 'err');
    else if (k === 'session_update' && d.slash_commands) { const c = this.getCur(); if (c) this.cmdCache.set(c.chat_id, { slash_commands: d.slash_commands, skills: d.skills || [], agents: d.agents || [], mcp: d.mcp_servers || [] }); }
  }
  /* ---------- transcript (paged, chunked, lazy) ---------- */
  openTool(tool) {
    const z = tool._lazy; if (!z || !tool.classList.contains('open')) return;
    tool._lazy = null;
    tool.querySelector(':scope > .tool-body').innerHTML = this.toolBody(tool._name, tool._input, z.output, z.failed)
      + (z.trunc ? `<button type="button" class="btn" data-expand="${z.idx}" data-what="output">Show full output</button>` : '');
  }
  renderOld(m) {
    const ts = m.ts;
    if (m.tool || m.kind === 'tool_use') {
      const id = m.id || `h${++this.mid}`;
      this.toolStart({ tool: m.tool, tool_use_id: id, input: m.input, parent: m.parent }, ts);
      if (m.output != null) this.toolResult({ tool_use_id: id, output: m.output, state: m.error ? 'failed' : 'done', truncated: m.truncated, i: m.i });
    } else if (m.kind === 'thinking') this.closeThinking(m.text);
    else {
      this._lastMsg = null;
      if (m.role === 'user') this.addUser(m.text || '', null, ts); else this.closeText(m.text, ts, m.parent);
      const el = this._lastMsg;
      if (m.truncated && el) { el.querySelector('.msg-meta').insertAdjacentHTML('afterbegin', `<button type="button" class="btn" data-expand="${m.i}" data-what="text">Show full message (${Number(m.text_len || 0).toLocaleString()} chars)</button>`); }
    }
  }
  /* Render `list` 20 messages (≤12 ms) per animation frame. `into` = detached container for the prepend case. */
  renderChunks(list, gen, into) {
    return new Promise((resolve) => {
      let i = 0;
      const step = () => {
        if (gen !== this._gen) { resolve(false); return; }
        const t0 = performance.now(); this._hist = true; this._into = into || null;
        try { for (let n = 0; i < list.length && n < 20 && performance.now() - t0 < 12; n++, i++) this.renderOld(list[i]); }
        finally { this._hist = false; this._into = null; }
        if (!into) { this.updateEmpty(); this.el.scroll.scrollTop = this.el.scroll.scrollHeight; }
        if (i < list.length) requestAnimationFrame(step); else resolve(true);
      };
      step();
    });
  }
  async loadTranscript(messages, meta) {
    this.reset(); const gen = this._gen;
    this._meta = meta && meta.has_more ? { ...meta } : null;
    if (this._meta) this.showLoadEarlier();
    await this.renderChunks(messages || [], gen);
    if (gen === this._gen) this.toBottom(true);
  }
  showLoadEarlier() {
    let b = this.el.log.querySelector(':scope > .load-earlier');
    if (!this._meta) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement('button'); b.type = 'button'; b.className = 'btn load-earlier'; this.el.log.prepend(b); }
    b.textContent = `Load earlier (${this._meta.next_before} older messages)`;
  }
  async loadEarlier(btn) {
    const cur = this.getCur(); const m = this._meta; if (!cur || !m || btn.disabled) return;
    btn.disabled = true; const gen = this._gen;
    try {
      const t = await this.api(`/api/sessions/${cur.source || 'claude'}/${encodeURIComponent(cur.session)}?before=${m.next_before}&limit=80`);
      if (gen !== this._gen) return;
      const box = document.createElement('div'); const saved = { lc: this.lastClosed, st: this.stream };
      this.stream = { text: null, thinking: null };
      await this.renderChunks(t.messages || [], gen, box);
      this.lastClosed = saved.lc; this.stream = saved.st;
      if (gen !== this._gen) return;
      const sc = this.el.scroll; const h0 = sc.scrollHeight; const top0 = sc.scrollTop;
      btn.after(...box.childNodes);
      sc.scrollTop = top0 + (sc.scrollHeight - h0);   // keep the reader's place
      this._meta = t.meta && t.meta.has_more ? { ...t.meta } : null; this.showLoadEarlier();
    } catch (e) { this.toast(`Could not load earlier messages: ${e.message}`, 'cherry'); }
    btn.disabled = false;
  }
  async expandMsg(btn) {
    const cur = this.getCur(); if (!cur) return; btn.disabled = true;
    try {
      const t = await this.api(`/api/sessions/${cur.source || 'claude'}/${encodeURIComponent(cur.session)}?expand=${btn.dataset.expand}`);
      const host = btn.closest('.msg, .tool');
      if (btn.dataset.what === 'text') { host._raw = t.text; const bub = host.querySelector('.bubble'); bub.style.whiteSpace = ''; bub.innerHTML = md(t.text); host._lazyMd = false; btn.remove(); }
      else { host.querySelector(':scope > .tool-body').innerHTML = this.toolBody(host._name, host._input, t.output, false); }
    } catch (e) { this.toast(`Could not load full text: ${e.message}`, 'cherry'); btn.disabled = false; }
  }

  /* ---------- composer ---------- */
  setBusy(b) {
    this.busy = b; this.el.stop.hidden = !b; this.el.send.textContent = b ? 'Queue' : 'Send';
    this.onBusy(b);
  }
  bindComposer() {
    const { ta, form, file, pane, drop } = this.el;
    const grow = () => { ta.style.height = 'auto'; ta.style.height = Math.min(220, ta.scrollHeight) + 'px'; };
    ta.addEventListener('input', () => { grow(); this.updatePalette(); });
    ta.addEventListener('click', () => this.updatePalette());
    ta.addEventListener('keydown', (e) => {
      if (this.pal && !this.el.pal.hidden) {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); this.movePal(e.key === 'ArrowDown' ? 1 : -1); return; }
        if (e.key === 'Enter' || e.key === 'Tab') { if (this.pal.items.length) { e.preventDefault(); this.pickPal(this.pal.sel); return; } }
        if (e.key === 'Escape') { e.preventDefault(); this.closePal(); return; }
      }
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
      else if (e.key === 'Escape' && this.busy) { e.preventDefault(); this.interrupt(); }
    });
    form.addEventListener('submit', (e) => { e.preventDefault(); this.submit(); grow(); });
    this.el.stop.addEventListener('click', () => this.interrupt());
    document.getElementById('btn-attach').addEventListener('click', () => file.click());
    document.getElementById('btn-mic').addEventListener('click', () => this.onMic());
    file.addEventListener('change', () => { this.addFiles(file.files); file.value = ''; });
    ta.addEventListener('paste', (e) => { const f = e.clipboardData && e.clipboardData.files; if (f && f.length) { e.preventDefault(); this.addFiles(f); } });
    let depth = 0;
    pane.addEventListener('dragenter', (e) => { if ([...(e.dataTransfer?.types || [])].includes('Files')) { depth++; drop.hidden = false; } });
    pane.addEventListener('dragover', (e) => { if (!drop.hidden) e.preventDefault(); });
    pane.addEventListener('dragleave', () => { if (--depth <= 0) { depth = 0; drop.hidden = true; } });
    pane.addEventListener('drop', (e) => { if (drop.hidden) return; e.preventDefault(); depth = 0; drop.hidden = true; this.addFiles(e.dataTransfer.files); });
    this.el.pal.addEventListener('mousedown', (e) => { const it = e.target.closest('.pal-item'); if (it) { e.preventDefault(); this.pickPal(Number(it.dataset.i)); } });
    this.el.attach.addEventListener('click', (e) => { const x = e.target.closest('.x'); if (x) { this.atts.splice(Number(x.dataset.i), 1); this.renderAtts(); } });
    this.el.queue.addEventListener('click', (e) => { const x = e.target.closest('.x'); if (x) { this.queue.splice(Number(x.dataset.i), 1); this.renderQueue(); } });
  }
  setText(t, append) {
    const ta = this.el.ta; ta.value = append && ta.value ? ta.value.replace(/\s*$/, ' ') + t : t;
    ta.dispatchEvent(new Event('input')); ta.focus();
  }
  async addFiles(list) {
    for (const f of [...(list || [])]) {
      if (f.size > 15 * 1024 * 1024) { this.toast(`${f.name} is over 15 MB — skipped`, 'tangerine'); continue; }
      const base64 = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(',')[1] || ''); r.onerror = () => res(''); r.readAsDataURL(f); });
      this.atts.push({ name: f.name, mime: f.type || 'application/octet-stream', base64 });
    }
    this.renderAtts();
  }
  renderAtts() {
    this.el.attach.hidden = !this.atts.length;
    this.el.attach.innerHTML = this.atts.map((a, i) => `<span class="chip">${a.mime.startsWith('image/') ? '🖼' : '📄'} ${esc(clip(a.name, 28))}<button type="button" class="x" data-i="${i}" aria-label="Remove ${esc(a.name)}">✕</button></span>`).join('');
  }
  renderQueue() {
    this.el.queue.hidden = !this.queue.length;
    this.el.queue.innerHTML = this.queue.map((q, i) => `<span class="chip">⏳ ${esc(clip(q.text, 36))}<button type="button" class="x" data-i="${i}" aria-label="Remove queued message">✕</button></span>`).join('');
  }
  async submit() {
    const text = this.el.ta.value.trim(); const atts = this.atts;
    if (!text && !atts.length) return;
    if (this.readOnly) { this.toast('Read-only view — press “Continue here” (left of the box) to chat', 'lemon'); return; }
    this.el.ta.value = ''; this.atts = []; this.renderAtts(); this.closePal();
    if (this.busy) { this.queue.push({ text, attachments: atts }); this.renderQueue(); return; }
    await this.sendNow(text, atts);
  }
  async sendNow(text, attachments) {
    let cur = this.getCur();
    if (!cur || !cur.chat_id) cur = await this.onNeedChat(text);
    if (!cur || !cur.chat_id) { this.el.ta.value = text; return; }
    this.addUser(text, attachments); this.echo.push(text); this.setBusy(true); this.lastText = '';
    try { await this.api(`/api/chat/${encodeURIComponent(cur.chat_id)}/send`, { method: 'POST', body: { text, attachments } }); }
    catch (e) { this.addSys(`⚠ Not sent: ${e.message}`, 'err'); this.setBusy(false); }
  }
  flushQueue() {
    if (!this.queue.length || this.busy) return;
    const q = this.queue.shift(); this.renderQueue(); this.sendNow(q.text, q.attachments);
  }
  async interrupt() {
    const cur = this.getCur(); if (!cur || !cur.chat_id) return;
    try { await this.api(`/api/chat/${encodeURIComponent(cur.chat_id)}/interrupt`, { method: 'POST', body: {} }); this.addSys('Stopping…'); }
    catch (e) { this.toast(`Stop failed: ${e.message}`, 'cherry'); }
  }

  /* ---------- `/` palette + `@` picker ---------- */
  async commands() {
    const cur = this.getCur(); const id = cur && cur.chat_id;
    if (id && !this.cmdCache.has(id)) {
      try { this.cmdCache.set(id, await this.api(`/api/chat/${encodeURIComponent(id)}/commands`)); } catch { this.cmdCache.set(id, {}); }
    }
    return (id && this.cmdCache.get(id)) || {};
  }
  async updatePalette() {
    const ta = this.el.ta; const before = ta.value.slice(0, ta.selectionStart);
    let m;
    if ((m = before.match(/^\/([\w:.-]*)$/))) {
      const q = m[1].toLowerCase(); const c = await this.commands();
      const name = (x) => (typeof x === 'string' ? x : x.name || x.command || '').replace(/^\//, '');
      const desc = (x) => (typeof x === 'string' ? '' : x.description || '');
      const builtin = [['compact', 'Summarise the conversation to free context'], ['clear', 'Start fresh in this session'], ['cost', 'Token spend so far'], ['context', 'What fills the context window'], ['memory', 'Edit memory files'], ['model', 'Switch model'], ['help', 'Commands help']];
      const seen = new Set(); const items = [];
      const push = (sec, label, d, insert, ro) => { if (!label.toLowerCase().includes(q)) return; const key = sec + label; if (seen.has(key)) return; seen.add(key); items.push({ sec, label, desc: d, insert, ro }); };
      builtin.forEach(([n, d]) => push('Commands', '/' + n, d, '/' + n + ' '));
      (c.slash_commands || []).forEach((x) => push('Commands', '/' + name(x), desc(x), '/' + name(x) + ' '));
      (c.skills || []).forEach((x) => push('Skills', '/' + name(x), desc(x) || 'skill', '/' + name(x) + ' '));
      (c.agents || []).forEach((x) => push('Send to worker…', name(x), desc(x) || 'subagent', `Use the ${name(x)} agent to `));
      (c.mcp || []).forEach((x) => push('MCP servers (read-only)', name(x), typeof x === 'string' ? '' : x.status || '', null, true));
      this.openPal({ mode: 'slash', items, start: 0, end: before.length });
    } else if ((m = before.match(/(^|\s)@([\w./-]*)$/))) {
      const q = m[2]; const start = before.length - q.length - 1; const cur = this.getCur();
      clearTimeout(this.fileT);
      this.fileT = setTimeout(async () => {
        let files = [];
        try { files = await this.api(`/api/files?cwd=${encodeURIComponent((cur && cur.cwd) || '')}&q=${encodeURIComponent(q)}`); } catch { files = []; }
        const items = (Array.isArray(files) ? files : files.files || []).slice(0, 50).map((f) => { const p = typeof f === 'string' ? f : f.path; return { sec: 'Files', label: p, desc: '', insert: '@' + p + ' ' }; });
        this.openPal({ mode: 'file', items, start, end: before.length });
      }, 120);
    } else this.closePal();
  }
  openPal(p) {
    this.pal = { ...p, sel: Math.max(0, p.items.findIndex((i) => !i.ro)) };
    const el = this.el.pal; let sec = '';
    el.innerHTML = p.items.length ? p.items.map((it, i) => `${it.sec !== sec ? `<div class="pal-sec">${esc((sec = it.sec))}</div>` : ''}<div class="pal-item${i === this.pal.sel ? ' sel' : ''}" role="option" data-i="${i}" aria-selected="${i === this.pal.sel}"><b>${esc(it.label)}</b><span>${esc(it.desc)}</span></div>`).join('')
      : `<div class="pal-sec">${p.mode === 'file' ? 'No matching files' : 'No matching commands'}</div>`;
    el.hidden = false;
  }
  movePal(d) {
    const n = this.pal.items.length; if (!n) return;
    let i = this.pal.sel; for (let k = 0; k < n; k++) { i = (i + d + n) % n; if (!this.pal.items[i].ro) break; }
    this.pal.sel = i;
    this.el.pal.querySelectorAll('.pal-item').forEach((x) => { const on = Number(x.dataset.i) === i; x.classList.toggle('sel', on); x.setAttribute('aria-selected', on); if (on) x.scrollIntoView({ block: 'nearest' }); });
  }
  pickPal(i) {
    const it = this.pal && this.pal.items[i]; if (!it) return;
    if (it.ro) { this.toast(`${it.label}: ${it.desc || 'MCP server'}`, 'sky'); return; }
    const ta = this.el.ta; const v = ta.value;
    ta.value = v.slice(0, this.pal.start) + it.insert + v.slice(this.pal.end);
    const c = this.pal.start + it.insert.length; ta.setSelectionRange(c, c); this.closePal(); ta.focus();
  }
  closePal() { this.pal = null; this.el.pal.hidden = true; }
}
