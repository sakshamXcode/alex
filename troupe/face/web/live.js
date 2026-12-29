// The Live screen: what ALEX is saying, what it is changing, and which sessions are running.
import { html, render, useState, useEffect, useLayoutEffect, useRef } from './vendor/preact.js';
import { api, getToken } from './api.js';

const post = (path, body) => api(path, { method: 'POST', body });
const when = (at) => (at ? new Date(at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');
const plain = (text) => String(text).replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|`/g, '');
const short = (path) => String(path || '').split('/').slice(-2).join('/');

/** Line diff (longest common subsequence); the inputs are small clipped edit chunks. */
export function lineDiff(before, after) {
  const a = before ? before.split('\n') : [], b = after ? after.split('\n') : [];
  const L = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--) L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const rows = []; let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) { rows.push({ op: 'same', text: a[i] }); i++; j++; }
    else if (j < b.length && (i >= a.length || L[i][j + 1] >= L[i + 1][j])) rows.push({ op: 'add', text: b[j++] });
    else rows.push({ op: 'del', text: a[i++] });
  }
  return rows;
}

const Rows = ({ rows, mono }) => html`<div class=${'rows' + (mono ? ' mono' : '')}>${rows.map((r) => html`<div class=${'row ' + r.op}>${r.text || ' '}</div>`)}</div>`;

function Talk({ lines }) {
  const [text, setText] = useState(''), [note, setNote] = useState('');
  const box = useRef(null);
  const last = lines.length ? lines[lines.length - 1].at : 0;
  useLayoutEffect(() => { if (box.current) box.current.scrollTop = box.current.scrollHeight; }, [last]);
  const send = async (e) => {
    e.preventDefault(); const said = text.trim(); if (!said) return;
    setText(''); setNote('Sent…');
    try { const r = await post('/api/alex/say', { text: said }); setNote(r && r.kind !== 'brain' ? r.text || '' : ''); }
    catch (err) { setNote(err.message); }
  };
  return html`<section class="panel talk">
    <h2>Conversation</h2>
    <div class="scroll" ref=${box}>${lines.map((l) => html`<div class=${'bubble ' + l.who}><small>${l.who === 'you' ? 'You' : 'ALEX'} · ${when(l.at)}</small>${plain(l.text)}</div>`)}
      ${!lines.length && html`<p class="faint">Nothing said yet.</p>`}</div>
    ${note && html`<p class="faint">${note}</p>`}
    <form onSubmit=${send}><input value=${text} onInput=${(e) => setText(e.target.value)} placeholder="Tell ALEX…" aria-label="Tell ALEX" /><button class="chip-btn accent">Send</button></form>
  </section>`;
}

function Changes({ edits }) {
  if (!edits.length) return html`<p class="faint">No file changes yet. They appear here as ALEX or any session edits.</p>`;
  return html`${[...edits].reverse().map((e) => html`<article class="edit" key=${e.at + e.file}>
    <header><b title=${e.file}>${short(e.file)}</b><small>${e.tool} · ${when(e.at)}</small></header>
    <${Rows} rows=${lineDiff(e.before, e.after)} mono /></article>`)}`;
}

function Session({ s }) {
  const [open, setOpen] = useState(false), [text, setText] = useState(''), [note, setNote] = useState('');
  const send = async (e) => {
    e.preventDefault(); if (!text.trim()) return;
    try { const r = await post('/api/alex/session_send', { session: s.session, text }); setText(''); setNote(r.text || r.reply || r.error || 'Sent'); }
    catch (err) { setNote(err.message); }
  };
  const state = s.open ? s.state : 'closed';
  return html`<li>
    <button class="session" onClick=${() => setOpen(!open)} aria-expanded=${open}>
      <span class=${'dot ' + state}></span><b>${s.repo || '?'}</b><small>${state}${s.by_alex ? ' · ALEX' : ''}</small>
      <span class="faint title">${s.title || ''}</span></button>
    ${open && html`<form onSubmit=${send}><input value=${text} onInput=${(e) => setText(e.target.value)} placeholder="Message this session…" aria-label="Message this session" /><button class="chip-btn">Send</button></form>`}
    ${note && html`<p class="faint">${note}</p>`}
  </li>`;
}

function App() {
  const [d, setData] = useState(null), [error, setError] = useState('');
  useEffect(() => {
    let stop = false, timer;
    const tick = async () => {
      try {
        const r = await api('/api/alex/live?page=1');
        if (stop) return;
        setData(r); setError('');
      } catch (e) { setError(getToken() ? e.message : 'Open this page from ALEX (it needs the local token).'); }
      if (!stop) timer = setTimeout(tick, 1000);
    };
    tick();
    return () => { stop = true; clearTimeout(timer); };
  }, []);

  if (!d) return html`<p class="boot">${error || 'Connecting to ALEX…'}</p>`;
  const busy = d.chats.filter((c) => c.busy);
  const working = busy.length || d.sessions.some((s) => s.open && s.state === 'working' && s.by_alex);
  return html`
    <header class="top">
      <div class=${'orb ' + (error ? 'off' : working ? 'busy' : d.state || '')}></div>
      <div><h1>ALEX</h1><p class="faint">${error ? `Not reachable: ${error}` : working ? 'Working' : d.state === 'awake' ? 'Listening' : 'Standing by'}</p></div>
      <nav><a class="chip-btn" href="/home">Home</a><a class="chip-btn" href="/">Desk</a>
        <button class="chip-btn" onClick=${() => confirm('Restart ALEX now? The code is tested first.') && post('/api/alex/restart', { reason: 'restart button on the Live screen' })}>Restart</button></nav>
    </header>
    ${d.restart && html`<div class="notice">Restarting: ${d.restart.reason}</div>`}
    ${d.waiting.length > 0 && html`<div class="notice warn">${d.waiting.length} request(s) waiting for your Allow. <a href="/">Open the Desk</a></div>`}
    <main>
      <${Talk} lines=${d.conversation} />
      <section class="panel work">
        <h2>Changes</h2>
        <div class="scroll"><${Changes} edits=${d.edits} /></div>
      </section>
      <aside class="panel side">
        <h2>Sessions</h2>
        <ul>${d.sessions.map((s) => html`<${Session} key=${s.session} s=${s} />`)}</ul>
        ${!d.sessions.length && html`<p class="faint">If you allowed sessions in alex setup, they appear here when they start.</p>`}
        ${d.jobs.length > 0 && html`<h2>Jobs</h2><ul>${[...d.jobs].reverse().map((j) => html`<li class="job"><span class=${'dot ' + j.state}></span><b>${j.title}</b><small>${j.state}</small><span class="faint title">${j.summary || ''}</span></li>`)}</ul>`}
      </aside>
    </main>`;
}

render(html`<${App} />`, document.getElementById('app'));
