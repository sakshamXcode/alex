// troupe home — A.L.E.X widget: the Desk orb, state from `alex_state`, live `transcript`,
// greeting, micro-swarm dots from `swarm`, mute. Hold the orb to talk (browser speech) → POST /api/alex/say.
import { Orb } from '../orb.js';
import { speakLong, stopSpeaking } from '../speech.js'; // the same voice the Desk uses to read chat replies aloud

const LABEL = { idle: 'Idle', listening: 'Listening', thinking: 'Thinking', speaking: 'Speaking', waiting: 'Needs you', muted: 'Muted' };

export default {
  id: 'alex', title: 'A.L.E.X', aliases: ['alex', 'a.l.e.x', 'orb', 'assistant'], layout: { x: 0, y: 0, w: 4, h: 6 },
  mount(body, ctx) {
    body.innerHTML = `<div class="alex"><div class="st" aria-live="polite"><b>Idle</b> <span class="what"></span></div>
      <div class="orbwrap"><canvas tabindex="0" aria-label="Voice orb. Hold to talk"></canvas></div>
      <div class="livepill" hidden aria-live="polite"></div><div class="interim" aria-hidden="true"></div>
      <div class="listenbar" hidden aria-hidden="true"><i></i></div>
      <div class="jobs" aria-label="Heavy work" hidden></div>
      <div class="tlog" role="log" aria-label="Conversation with ALEX" aria-live="polite" hidden></div>
      <div class="caption" aria-live="polite"><span class="ct">ALEX</span><span class="say"></span><span class="cd" hidden></span></div>
      <div class="tr" aria-live="polite"></div><div class="swarm" aria-label="Micro-swarm"></div>
      <div class="acts"><button class="btn mute" aria-pressed="false" title="Turn the microphone off / on">Mute microphone</button><button class="btn stop" hidden>Stop talking</button><button class="btn ask">What are you doing?</button><button class="btn big-talk" title="Open the talking screen full size">&#10530; Talk screen</button></div>
      <div class="muted small brain-note" hidden>Brain is off — screen commands still work.</div></div>`;
    const $ = (s) => body.querySelector(s);
    const wrap = $('.alex'); const frame = () => body.closest('.w'); let muted = false, state = 'idle', narrating = false;
    const orb = new Orb($('canvas'), {
      onTranscript: (text, final) => { tr(text, final); if (final && text) submit(text); }, // the mic button stays a manual toggle
      onNote: (t) => ctx.toast(t),
      onState: (s) => { wrap.classList.toggle('ring', s === 'listening'); mark(s); },
    });
    const REDUCED = matchMedia('(prefers-reduced-motion: reduce)');
    /* ---- talking screen: "You" bubbles, streamed ALEX text, heavy-work chips. Text never waits for the voice. ---- */
    const log = [], tlog = $('.tlog'), jobsEl = $('.jobs'), jobs = new Map(); let rafT = null;
    const norm = (t) => String(t || '').replace(/\s+/g, ' ').trim().toLowerCase();
    // Merge only the SAME line arriving twice within a few seconds (reply + narration of one answer).
    // A repeated answer to a new question must get its own bubble.
    const sameRecent = (role, text) => { const t = norm(text), now = Date.now(); return t ? log.slice(-4).reverse().find((e) => e.role === role && norm(e.target) === t && now - e.born < 4000) : null; };
    const stick = () => { if (tlog.dataset.pin !== '0') tlog.scrollTop = tlog.scrollHeight; };
    tlog.addEventListener('scroll', () => { tlog.dataset.pin = tlog.scrollHeight - tlog.scrollTop - tlog.clientHeight < 40 ? '1' : '0'; });
    const paint = () => { // fade older exchanges; greeting line only while the log is empty
      tlog.hidden = !log.length; $('.caption').hidden = log.length > 0;
      log.forEach((e, i) => { const age = log.length - 1 - i; e.el.style.opacity = age < 4 ? '' : String(Math.max(0.35, 1 - (age - 3) * 0.1)); });
    };
    const tick = () => {
      let more = false;
      for (const e of log) if (!e.typing && e.shown < e.target.length) { e.shown = Math.min(e.target.length, e.shown + Math.max(2, Math.ceil((e.target.length - e.shown) / 10))); e.bt.textContent = e.target.slice(0, e.shown); more = true; }
      stick(); rafT = more ? requestAnimationFrame(tick) : null;
    };
    const reveal = (e) => {
      if (e.role === 'you' || REDUCED.matches || document.hidden) { e.shown = e.target.length; e.bt.textContent = e.target; stick(); return; }
      if (!rafT) rafT = requestAnimationFrame(tick);
    };
    const upsert = (key, role, text, o = {}) => {
      let e = log.find((x) => x.key === key);
      if (!e && text) { const same = sameRecent(role, text); if (same) { same.key = key; e = same; } }
      if (!e) {
        const el = document.createElement('div'); el.innerHTML = '<span class="who"></span><span class="bt"></span><span class="bd" hidden></span>'; tlog.appendChild(el);
        e = { key, role, el, bt: el.querySelector('.bt'), target: '', shown: 0, typing: false, born: Date.now() }; log.push(e);
        while (log.length > 20) log.shift().el.remove(); // ~10 exchanges kept
      }
      e.role = role; e.el.className = `bub b-${role}${o.cls ? ' ' + o.cls : ''}`; e.el.querySelector('.who').textContent = o.title || (role === 'you' ? 'You' : 'ALEX');
      if (o.typing) { if (!e.target) { e.typing = true; e.bt.innerHTML = '<i class="dots"><b></b><b></b><b></b></i>'; } }
      else if (text != null) {
        if (e.typing) { e.typing = false; e.bt.textContent = ''; e.shown = 0; }
        if (text !== e.target) { if (!text.startsWith(e.target.slice(0, e.shown))) e.shown = 0; e.target = text; reveal(e); }
      }
      if (o.detail != null) { const bd = e.el.querySelector('.bd'); bd.textContent = o.detail; bd.hidden = !o.detail; }
      paint(); stick(); return e;
    };
    const reply = (d) => {
      const id = String(d.id ?? 'x'), text = String(d.text ?? ''), st = d.stage;
      if (st === 'heard') upsert(`r:${id}:you`, 'you', text);
      else if (st === 'thinking') { upsert(`r:${id}`, 'alex', null, { typing: true }); if (!muted) setState('thinking', 'working on it'); }
      else if (st === 'text' || st === 'done') { upsert(`r:${id}`, 'alex', text); if (st === 'done') noteSaid(text, false); if (st === 'done' && state === 'thinking') setState('idle'); }
      else if (st === 'error') { upsert(`r:${id}`, 'alex', text || 'Something went wrong.', { cls: 'err' }); if (state === 'thinking') setState('idle'); }
    };
    const secs = (t) => { const n = typeof t === 'number' ? (t < 1e12 ? t * 1000 : t) : Date.parse(t); return Number.isNaN(n) || !n ? Date.now() : n; };
    const jobDraw = (j) => {
      const m = Math.max(0, Math.floor((Date.now() - j.start) / 1000)), clk = `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}`;
      j.el.className = `jobchip ${j.state}`;
      j.el.innerHTML = j.state === 'running' ? `<i class="spin"></i><b>${ctx.esc(j.title)}</b><span>${clk}</span>` : j.state === 'done' ? `<span class="tick">&#10003;</span><b>${ctx.esc(j.title)}</b><span>${ctx.esc(j.summary || 'done')}</span>` : `<span class="tick">&#10005;</span><b>${ctx.esc(j.title)}</b><span>${ctx.esc(j.summary || 'failed')}</span>`;
    };
    const job = (d) => {
      const id = String(d.id ?? 'j'); let j = jobs.get(id);
      if (!j) { j = { el: document.createElement('div'), start: secs(d.started) }; jobs.set(id, j); jobsEl.appendChild(j.el); }
      Object.assign(j, { state: d.state || 'running', title: d.title || 'Heavy work', summary: d.summary }); jobDraw(j); jobsEl.hidden = false;
      if (j.state !== 'running') {
        upsert(`j:${id}`, 'alex', `${j.state === 'done' ? '✓' : '✕'} ${j.title}${j.summary ? ' — ' + j.summary : ''}`, j.state === 'failed' ? { cls: 'err' } : {});
        setTimeout(() => { j.el.remove(); jobs.delete(id); jobsEl.hidden = !jobs.size; }, 45000);
      }
    };
    setInterval(() => { for (const j of jobs.values()) if (j.state === 'running') jobDraw(j); }, 1000);
    const refreshStop = () => { $('.stop').hidden = !(narrating || state === 'speaking' || P.playing); };
    /* ---- ALEX's voice plays INSIDE this page (WebAudio) so Chrome's echo cancellation can remove it; recognition never pauses ---- */
    const post = (path, body) => ctx.api(path, { method: 'POST', body }).catch(() => {});
    const wordsOf = (t) => norm(t).replace(/[^a-z0-9' ]+/g, ' ').split(' ').filter(Boolean);
    const NAME = /\b(?:alex|alec|alix|alexa|alexis|aleks|alecks)\b[\s,.:;!?-]*/gi;
    const WAKE = /\b(?:alex|alec|alix|aleks|alecks)\b[\s,.:;!?-]*wake[\s-]*up\b[\s,.:;!?-]*/i; // the only phrase that wakes a sleeping ALEX
    const hasName = (t) => { NAME.lastIndex = 0; const r = NAME.test(t); NAME.lastIndex = 0; return r; };
    const ENGINE = { v: 'browser' }; // 'browser' (the Desk's voice, default) or 'kitten' (local model voice)
    const P = { ac: null, gain: null, an: null, buf: null, next: 0, srcs: [], gen: 0, playing: false, abort: null, said: [], cur: null, id: null, endedAt: 0, nameInSpeech: false };
    const ensureAudio = () => {
      if (!P.ac) { const AC = window.AudioContext || window.webkitAudioContext; if (!AC) return null; P.ac = new AC(); P.gain = P.ac.createGain(); P.an = P.ac.createAnalyser(); P.an.fftSize = 512; P.buf = new Uint8Array(512); P.gain.connect(P.an); P.an.connect(P.ac.destination); }
      if (P.ac.state === 'suspended') P.ac.resume().catch(() => {});
      return P.ac;
    };
    ['pointerdown', 'keydown'].forEach((n) => addEventListener(n, () => { if (P.ac && P.ac.state === 'suspended') P.ac.resume().catch(() => {}); }, true)); // autoplay policy: first click unlocks
    const noteSaid = (text, active) => { const e = { words: new Set(wordsOf(text)), end: active ? 0 : Date.now() + 15000 }; P.said.push(e); if (P.said.length > 6) P.said.shift(); return e; }; // spoken (or about to be) text, for the echo filter
    const echoOf = (text) => { // mandatory: words (name aside) mostly present in what ALEX is/was just saying → it is ALEX's own voice
      const w = wordsOf(text.replace(NAME, ' ')); NAME.lastIndex = 0; if (!w.length) return false; const now = Date.now();
      const live = P.said.filter((e) => e.end === 0 || now - e.end < 10000).slice(-3); if (!live.length) return false;
      const hit = w.filter((x) => live.some((e) => e.words.has(x))).length; return hit / w.length >= 0.6;
    };
    // mic level (same AEC-enabled constraints) so a real "Alex" can be told apart from echo of ALEX's own "Alex"
    const M = { an: null, buf: null, base: 0.01, peak: 0, tried: false };
    const startMon = async () => {
      if (M.tried || !navigator.mediaDevices?.getUserMedia) return; M.tried = true;
      try {
        const st = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
        const AC = window.AudioContext || window.webkitAudioContext, ac = new AC(); M.an = ac.createAnalyser(); M.an.fftSize = 512; M.buf = new Uint8Array(512); ac.createMediaStreamSource(st).connect(M.an);
      } catch (e) { /* no mic level: the Stop button is the sure way to interrupt */ }
    };
    const loud = () => !!M.an && M.peak > Math.max(0.04, M.base * 2.5);
    setInterval(() => {
      let lvl = 0;
      if (M.an) { M.an.getByteTimeDomainData(M.buf); let q = 0; for (const b of M.buf) { const v = (b - 128) / 128; q += v * v; } lvl = Math.sqrt(q / M.buf.length); M.peak = Math.max(lvl, M.peak * 0.92); M.base = Math.max(0.003, M.base * (P.playing ? 0.95 : 0.99) + lvl * (P.playing ? 0.05 : 0.01)); }
      if (P.playing && P.an) { P.an.getByteTimeDomainData(P.buf); let q = 0; for (const b of P.buf) { const v = (b - 128) / 128; q += v * v; } orb.target = Math.min(1, Math.sqrt(q / P.buf.length) * 5); } // orb follows the real output level
    }, 50);
    const setVoice = (on) => {
      if (P.playing === on) return; P.playing = on;
      if (P.id != null) post('/api/alex/voice_state', { id: P.id, playing: on });
      if (on) setState('speaking', ''); else { P.endedAt = Date.now(); orb.target = 0; if (state === 'speaking') setState('idle'); }
      refreshStop();
    };
    const stopPlayback = () => { // instant: silence the output first, then tidy up
      waiting.length = 0; P.busy = false; P.gen++; if (P.gain) P.gain.gain.value = 0; try { P.abort && P.abort.abort(); } catch (e) { /* done */ }
      stopSpeaking();
      P.srcs.forEach((x) => { try { x.stop(); } catch (e) { /* ended */ } }); P.srcs = []; P.next = 0;
      if (P.cur) { P.cur.end = Date.now(); P.cur = null; } narrating = false; setVoice(false); refreshStop();
    };
    const speakBrowser = (d) => { // the Desk's voice engine: instant start, no model to load, same voice the user likes
      const full = String(d.text || (d.chunks || []).join(' ') || '').trim(); if (!full || !window.speechSynthesis) return false;
      const gen = ++P.gen; P.id = d.id ?? null; P.cur = noteSaid(full, true); P.nameInSpeech = hasName(full);
      upsert(`s:${P.id}`, 'alex', full);
      const fin = () => { if (gen !== P.gen) return; if (P.cur) P.cur.end = Date.now(); P.cur = null; setVoice(false); nextLine(); };
      speakLong(full, { onstart: () => { if (gen === P.gen) setVoice(true); },
        onboundary: () => { orb.target = 0.6; setTimeout(() => { orb.target = 0.1; }, 120); }, onend: fin });
      return true;
    };
    /* ---- a new line never cuts the one being said: it waits its turn, and the latest is always spoken ---- */
    const waiting = [];
    const speak = (d) => {
      if (P.busy) { waiting.push(d); while (waiting.length > 5) waiting.shift(); return; }
      sayNow(d);
    };
    const nextLine = () => { P.busy = false; const d = waiting.shift(); if (d) sayNow(d); };
    const sayNow = (d) => {
      P.busy = true; P.since = Date.now();
      if (ENGINE.v === 'browser' && speakBrowser(d)) return;
      const full = String(d.text || (d.chunks || []).join(' ') || '').trim();
      const chunks = (Array.isArray(d.chunks) && d.chunks.length ? d.chunks : [full]).map(String).filter(Boolean); if (!chunks.length) { nextLine(); return; }
      const ac = ensureAudio(); if (!ac) { nextLine(); return; }
      const gen = ++P.gen, ctrl = new AbortController(); P.abort = ctrl; P.id = d.id ?? null; P.cur = noteSaid(full, true); P.nameInSpeech = hasName(full);
      upsert(`s:${P.id}`, 'alex', full); // the words are on screen before (and while) the voice plays
      const tok = encodeURIComponent(ctx.token ? ctx.token() : '');
      const fetchBuf = (i) => fetch(`/api/alex/tts?text=${encodeURIComponent(chunks[i])}&t=${tok}`, { signal: ctrl.signal }).then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.arrayBuffer(); }).then((b) => ac.decodeAudioData(b));
      const pre = []; const need = (i) => (i < chunks.length ? (pre[i] || (pre[i] = fetchBuf(i), pre[i].catch(() => {}), pre[i])) : null); // prefetches nobody awaits yet must not log aborts
      need(0); need(1); // chunks 1 and 2 at once, then one ahead
      (async () => {
        let last = null;
        for (let i = 0; i < chunks.length; i++) {
          let buf; try { buf = await need(i); } catch (e) { if (gen !== P.gen) return; continue; }
          if (gen !== P.gen) return; need(i + 1);
          const src = ac.createBufferSource(); src.buffer = buf; src.connect(P.gain);
          const at = Math.max(ac.currentTime + 0.04, P.next); src.start(at); P.next = at + buf.duration; P.srcs.push(src); last = src;
          if (!P.playing) { P.gain.gain.value = 1; setVoice(true); }
        }
        const fin = () => { if (gen !== P.gen) return; if (P.cur) P.cur.end = Date.now(); P.cur = null; setVoice(false); nextLine(); };
        if (last) last.onended = fin; else fin();
      })();
    };
    const bargeIn = () => { stopPlayback(); post('/api/alex/hush', {}); };
    /* ---- always listening while Home is open: Chrome speech (same engine as the Desk), name rule on FINAL results ---- */
    let lastSent = { t: '', at: 0 }; const bar = $('.listenbar'), barI = bar.firstElementChild, pill = $('.livepill'), interimEl = $('.interim');
    const submit = (text, extra) => { // finals only, never twice within 3 s
      const t = norm(text); if (!t || (t === lastSent.t && Date.now() - lastSent.at < 3000)) return;
      lastSent = { t, at: Date.now() }; ctx.say(text, extra);
    };
    const barRun = (sec) => { barI.style.transition = 'none'; barI.style.width = '100%'; void barI.offsetWidth; barI.style.transition = `width ${sec}s linear`; barI.style.width = '0%'; bar.hidden = false; };
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    const A = { sid: 0, done: new Set(), watch: null, fastT: null, rec: null, errs: 0, denied: false, follow: 0, awake: false, resumeAt: 0, wasSpeaking: false, t: null, ft: null };
    const pending = () => !!document.querySelector('dialog[open], #canvas .btn.tap:not([disabled])'); // a confirm/tap is really waiting
    const speakingNow = () => P.playing || state === 'speaking' || !!(window.speechSynthesis && window.speechSynthesis.speaking);
    const openFollow = (sec = 30) => { // one follow-up window per reply / bare "Alex"; one send consumes it
      A.follow = Date.now() + sec * 1000; barRun(sec); clearTimeout(A.ft); A.ft = setTimeout(() => { if (Date.now() >= A.follow) { A.follow = 0; bar.hidden = true; } }, sec * 1000 + 50);
    };
    const closeFollow = () => { A.follow = 0; clearTimeout(A.ft); bar.hidden = true; };
    const go = (text, extra) => { // a final: obvious local commands run at once on the client, the rest goes to ALEX with no extra delay
      const d = ctx.fastKind(text); const t = norm(text);
      if (d && !(t === lastSent.t && Date.now() - lastSent.at < 3000)) { lastSent = { t, at: Date.now() }; ctx.fastRun(d, text); } else submit(text, extra);
    };
    const checkAwake = async () => { try { A.awake = !!(await ctx.api('/api/alex/home_open')).awake; } catch (e) { /* keep the last known state */ } return A.awake; };
    const handle = async (raw) => {
      const text = String(raw || '').replace(/\s+/g, ' ').trim(); if (!text) return;
      const w = WAKE.exec(text);
      if (w) {
        const rest = text.slice(w.index + w[0].length).replace(/[\s,.:;!?-]+$/, '');
        A.awake = true; openFollow(30); await ctx.say('alex wake up', { voice: true }); if (rest) go(rest); return;
      }
      if (!(await checkAwake())) return; // asleep: nothing else counts
      // awake: everything said is for ALEX, with or without his name
      if (hasName(text)) { const rest = text.replace(NAME, ' ').replace(/^[\s,.:;!?-]+|[\s,.:;!?-]+$/g, ''); NAME.lastIndex = 0; if (rest) go(rest); else submit('alex'); return; }
      if (!FILLER.test(text)) go(text, { ambient: true });
    };
    const FILLER = /^(?:(?:uh+|um+|hmm+|mm+|huh|ah+|oh|the|a|an|and|so|it|i|you|he|she|but|or)\b\W*)+$/i;
    const showNote = (t) => { pill.textContent = t; pill.hidden = !t; };
    // Early commit on INTERIM text: name rule passed (name heard or follow window open) + a certain local command + unchanged for 300 ms
    const fastWatch = (key, text, t0) => {
      if (A.done.has(key)) return; if (A.watch && A.watch.key === key && A.watch.text === text) return;
      clearTimeout(A.fastT); A.watch = null;
      NAME.lastIndex = 0; const named = NAME.test(text); NAME.lastIndex = 0;
      if (!A.awake || WAKE.test(text)) return;
      const rest = text.replace(NAME, ' ').replace(/^[\s,.:;!?-]+|[\s,.:;!?-]+$/g, ''); const d = rest && ctx.fastKind(rest); if (!d) return;
      A.watch = { key, text };
      A.fastT = setTimeout(() => {
        A.done.add(key); A.watch = null; lastSent = { t: norm(rest), at: Date.now() };
        ctx.fastRun(d, rest); console.debug(`[alex] fast path: heard → action ${Math.round(performance.now() - t0)} ms (${d.k})`);
      }, 300);
    };
    const stopRec = () => { A.open = null; const r = A.rec; A.rec = null; if (r) { r.onend = r.onerror = r.onresult = null; try { r.abort ? r.abort() : r.stop(); } catch (e) { /* already stopped */ } } interimEl.textContent = ''; };
    // Noise in the room can leave a sentence open for ever, or repeat itself; Chrome can also go silently deaf.
    const repeated = (t) => { const w = wordsOf(t); return w.length >= 4 && new Set(w).size * 2 <= w.length; };
    const unstick = () => {
      const o = A.open, now = Date.now();
      if (o && (now - o.at > 1400 || now - o.since > 15000)) { // unchanged: take it as said; endless: cut it off
        stopRec(); nextTry = 0;
        if (!A.done.has(o.key) && !repeated(o.text)) handle(o.text);
      } else if (A.rec && now - A.lastResult > 45000) { stopRec(); nextTry = 0; } // long quiet: a fresh ear costs nothing
    };
    const startRec = () => {
      if (A.rec || !SR) return;
      try {
        const sid = ++A.sid; A.lastResult = Date.now(); const r = new SR(); r.continuous = true; r.interimResults = true; r.lang = navigator.language || 'en-US'; A.rec = r;
        r.onresult = (e) => {
          A.errs = 0; A.lastResult = Date.now(); let interim = '', openKey = '';
          for (let i = e.resultIndex; i < e.results.length; i++) {
            const res = e.results[i], t = res[0].transcript, key = `${sid}:${i}`;
            if (echoOf(t)) { if (res.isFinal) { interimEl.textContent = ''; clearTimeout(A.fastT); A.watch = null; } continue; } // ALEX's own voice: never processed
            const named = hasName(t), talking = speakingNow(), tail = Date.now() - P.endedAt < 2500;
            if (named && (talking || tail)) {
              if (P.nameInSpeech && !loud()) continue; // ALEX said "Alex" himself and the mic is not clearly louder than the echo: ignore (Stop button is the sure way)
              if (talking) { bargeIn(); openFollow(30); } // "Alex" while ALEX speaks: silence at once, hush the server, listen
            } else if (talking) continue; // anything else heard during playback is dropped
            if (res.isFinal) { interimEl.textContent = ''; clearTimeout(A.fastT); A.watch = null; if (A.done.has(key)) continue; handle(t); } // already acted on from the interim text: skip
            else {
              interim += t; openKey = key; fastWatch(key, t, performance.now());
              // a lone "Alex": Chrome's final can take a second or more; act once the interim has held for 450 ms
              NAME.lastIndex = 0; const lone = NAME.test(t) && !t.replace(NAME, ' ').replace(/[\s,.:;!?-]+/g, ''); NAME.lastIndex = 0;
              clearTimeout(A.nameT);
              if (lone && A.awake && !talking && !A.done.has(key)) A.nameT = setTimeout(() => { if (A.done.has(key)) return; A.done.add(key); submit('alex'); openFollow(30); }, 450);
            }
          }
          interimEl.textContent = interim.trim();
          const open = interim.trim();
          if (!open) { A.open = null; } else if (!A.open) { A.open = { text: open, key: openKey, since: Date.now(), at: Date.now() }; } else if (open !== A.open.text) { A.open.text = open; A.open.key = openKey; A.open.at = Date.now(); }
        };
        r.onerror = (e) => {
          if (e.error === 'not-allowed' || e.error === 'service-not-allowed') { A.denied = true; ctx.toast('Browser speech is blocked — allow the microphone, or type in the box below.', 'bad'); }
          else if (e.error === 'network' || e.error === 'audio-capture') A.errs = Math.min(A.errs + 1, 4); // real faults: short backoff (max ~3 s)
          // no-speech / aborted are normal when it is quiet: restart at once, never back off (that was the "deaf for a while")
        };
        r.onend = () => { if (A.rec === r) { A.rec = null; interimEl.textContent = ''; if (!A.errs) nextTry = 0; } }; // restart on the very next tick
        r.start();
      } catch (err) { A.rec = null; A.errs++; }
    };
    var nextTry = 0; // (var: onend above restarts the loop by zeroing it)
    const tickRec = () => {
      unstick();
      const synth = window.speechSynthesis; // a line the browser silently dropped must not hold up the ones behind it
      if (P.busy && !P.playing && !(synth && (synth.speaking || synth.pending)) && Date.now() - P.since > 15000) nextLine();
      const sp = speakingNow(); if (sp) A.wasSpeaking = true;
      if (!sp && A.wasSpeaking) { A.wasSpeaking = false; if (!muted) openFollow(30); } // reply finished: one follow-up (never opened by ALEX's own words)
      const want = !!SR && !A.denied && !muted && shown && !document.hidden && !orb.talking; // full duplex: no pause while ALEX speaks
      if (want) startMon();
      if (!SR) showNote('Browser speech unavailable — the offline ears handle voice');
      else if (A.denied) showNote('🎙 Mic blocked — type below');
      else if (muted) showNote('');
      else if (A.rec) showNote(sp ? '🎙 Listening — say “Alex” to interrupt' : '🎙 Listening (Chrome)');
      else showNote(want ? '🎙 Starting…' : '');
      if (!want) { if (A.rec) stopRec(); return; }
      if (!A.rec && Date.now() >= nextTry) { startRec(); nextTry = Date.now() + (A.errs ? Math.min(3000, 300 * 2 ** A.errs) : 150); }
    };
    A.t = setInterval(tickRec, 120);
    checkAwake(); setInterval(checkAwake, 2000);
    document.addEventListener('visibilitychange', tickRec);
    const listen = () => openFollow(30); // a server "listen" nudge just opens the follow window; recognition is already running
    const mark = (s) => { const f = frame(); if (f) { f.dataset.state = s; f.classList.toggle('is-muted', muted); } };
    if (window.ResizeObserver) new ResizeObserver(() => { if (shown) orb.resize(); }).observe($('.orbwrap')); // orb follows its box on every screen size
    let shown = true; const start0 = orb.start.bind(orb); orb.start = () => { if (shown) start0(); }; // no drawing while closed
    const setState = (s, text) => {
      // "Needs you" only while a confirm/tap is really pending on screen; otherwise it is just idle
      if (s === 'waiting' && !document.querySelector('dialog[open], #canvas .btn.tap:not([disabled])')) s = 'idle';
      state = LABEL[s] ? s : 'idle'; if (muted && state !== 'muted') return;
      orb.setBase(state === 'muted' ? 'idle' : state); mark(state); refreshStop(); $('.st b').textContent = LABEL[state];
      $('.what').textContent = text ? `· ${text}` : '';
    };
    const tr = (text, final) => { const el = $('.tr'); el.textContent = text ? `“${text}”` : ''; el.classList.toggle('final', !!final); };
    const setMute = (m, quiet) => {
      muted = m; wrap.classList.toggle('muted', m); $('.mute').setAttribute('aria-pressed', String(m)); $('.mute').textContent = m ? 'Unmute microphone' : 'Mute microphone'; mark(m ? 'muted' : state);
      if (m) { orb.talk(false); orb.setBase('idle'); $('.st b').textContent = LABEL.muted; $('.what').textContent = '· not listening'; } else setState('idle');
      if (!quiet) {
        ctx.saveSettings({ muted: m }).catch((e) => ctx.toast(`Microphone setting was not saved: ${e.message}`, 'bad'));
        ctx.event('alex_state', { state: m ? 'muted' : 'idle', text: m ? 'Muted from Home' : 'Unmuted from Home' });
      }
    };
    $('.mute').addEventListener('click', () => setMute(!muted));
    $('.ask').addEventListener('click', () => ctx.say('what are you doing?'));
    // settings are the truth: a replayed idle must not undo a real mute
    ctx.on('ui_command', (ev) => { const d = ev.data && ev.data.action ? ev.data : ev; if (d.action === 'listen' && (!d.target || d.target === 'alex')) listen(); });
    ctx.on('alex_state', (ev) => { const d = ev.data || {}; if (d.state === 'muted') { if (!muted) setMute(true, true); } else { if (muted && d.state === 'idle' && !ctx.settings().muted) setMute(false, true); setState(d.state, d.text); } });
    ctx.on('transcript', (ev) => { const d = ev.data || {}; tr(d.text || '', d.final); if (d.final && d.text) { if (d.who === 'alex') upsert(`a:${norm(d.text)}`, 'alex', d.text); else upsert(`y:${norm(d.text)}`, 'you', d.text); } }); // who:'alex' is ALEX; anything else heard is the user
    ctx.on('reply', (ev) => reply(ev.data || {}));
    ctx.on('speak', (ev) => speak(ev.data || {}));
    ctx.on('speak_stop', () => stopPlayback());
    ctx.on('job', (ev) => job(ev.data || {}));
    ctx.on('greeting', (ev) => { if (!narrating) $('.say').textContent = (ev.data || {}).text || ''; });
    ctx.on('clap', (ev) => { wrap.animate?.([{ transform: 'scale(1)' }, { transform: 'scale(1.03)' }, { transform: 'scale(1)' }], { duration: 400 }); tr(`👏 × ${(ev.data || {}).count || 2}`, true); });
    ctx.on('swarm', (ev) => {
      const ws = ((ev.data || {}).workers || []).slice(0, 12);
      $('.swarm').innerHTML = ws.map((w) => `<span title="${ctx.esc(w.state || '')}"><i class="dot ${w.state === 'done' ? 'good' : w.state === 'failed' ? 'bad' : 'run'}"></i>${ctx.esc(w.label || w.id)}</span>`).join('');
      orb.setWorkers(ws.filter((w) => !['done', 'failed'].includes(w.state)).length);
    });
    const hush = () => { stopPlayback(); stopSpeaking(); orb.talk(false); narrating = false; refreshStop(); }; // voice stops, the text stays
    $('.stop').addEventListener('click', () => { hush(); post('/api/alex/hush', {}); }); // the button also hushes the server
    $('.big-talk').addEventListener('click', () => ctx.exec({ action: 'zoom', target: 'alex' }, true));
    // Live caption under the orb: what ALEX is saying / reading right now (home.js narration events); null = back to the greeting.
    const caption = (d) => { // narration (news / weather / skills) lands in the log too, deduped by text
      narrating = !!(d && d.text); refreshStop(); if (narrating) noteSaid(String(d.text), false);
      if (narrating) upsert(`n:${d.at || Date.now()}:${norm(d.text)}`, 'alex', String(d.text), { title: d.title || 'ALEX', detail: d.detail || '' });
      else if (!log.length) $('.say').textContent = ctx.greetLine();
    };
    return {
      hush, caption, setMuted: (m) => setMute(m, true), line: (role, text, o) => upsert(`l:${Date.now()}:${role}:${norm(text)}`, role, String(text), o), reply, job,
      update(d) { if (d && d.greeting && !narrating) $('.say').textContent = d.greeting; },
      settings(s) { ENGINE.v = s.voice_engine === 'kitten' ? 'kitten' : 'browser'; $('.brain-note').hidden = !!s.brain_enabled; if (muted !== !!s.muted) setMute(!!s.muted, true); if (!$('.say').textContent) $('.say').textContent = ctx.greetLine(); },
      show() { shown = true; mark(state); orb.resize(); orb.start(); }, hide() { shown = false; orb.stop(); orb.talk(false); },
      get orb() { return orb; }, toggleTalk() { if (!muted) orb.toggle(); }, toggleMute() { setMute(!muted); },
    };
  },
};
