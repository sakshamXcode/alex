// troupe face — voice orb: canvas-2D metaball (4 blobs + worker satellites), state colours,
// Web Audio mic reactivity, Web Speech push-to-talk, optional read-aloud. Pauses when hidden; reduced motion → fades.
import { speakLong, stopSpeaking } from './speech.js';

const STATE_TOKEN = { idle: '--violet', listening: '--pink', thinking: '--lemon', speaking: '--mint', waiting: '--tangerine' };
const hex = (h) => { h = h.trim().replace('#', ''); if (h.length === 3) h = h.replace(/./g, '$&$&'); const n = parseInt(h, 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; };

export class Orb {
  constructor(canvas, { onTranscript = () => {}, onNote = () => {}, onState = () => {}, onChunk = () => {} } = {}) {
    this.cv = canvas; this.ctx = canvas.getContext('2d', { willReadFrequently: false });
    Object.assign(this, { onTranscript, onNote, onState, onChunk });
    this.state = 'idle'; this.base = 'idle'; this.level = 0; this.target = 0; this.sats = 0; this.t = 0;
    this.col = [123, 47, 247]; this.colTo = this.col; this.talking = false; this.say = false;
    this.reduced = matchMedia('(prefers-reduced-motion: reduce)');
    this.readColours(); this.resize();
    new MutationObserver(() => { this.readColours(); this.setState(this.state, true); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    document.addEventListener('visibilitychange', () => (document.hidden ? this.stop() : this.start()));
    this.reduced.addEventListener?.('change', () => this.start());
    this.bindInput(); this.start();
  }
  readColours() {
    const cs = getComputedStyle(document.documentElement);
    this.palette = {}; for (const [k, v] of Object.entries(STATE_TOKEN)) this.palette[k] = hex(cs.getPropertyValue(v) || '#7B2FF7');
    this.line = hex(cs.getPropertyValue('--line') || '#0E0519');
  }
  resize() {
    const dpr = Math.min(2, window.devicePixelRatio || 1); const css = this.cv.clientWidth || 104;
    const px = Math.min(380, Math.round(css * dpr)); // big centre-stage orb: the metaball field stays cheap, CSS scales it up
    if (this.cv.width !== px) { this.cv.width = px; this.cv.height = px; }
    this.S = px; this.img = this.ctx.createImageData(px, px); this.field = new Float32Array(px * px);
  }

  /* ---------- state ---------- */
  setBase(s) { this.base = s; if (!this.talking && !this.speaking) this.setState(s); }
  setState(s, force) {
    if (s === this.state && !force) return; this.state = s; this.colTo = this.palette[s] || this.palette.idle;
    this.cv.dataset.state = s; this.cv.setAttribute('aria-label', `Voice orb — ${s}. Hold to talk`);
    this.onState(s); if (this.reduced.matches) this.draw();
  }
  setWorkers(n) { this.sats = Math.max(0, Math.min(6, n | 0)); if (this.reduced.matches) this.draw(); }

  /* ---------- loop ---------- */
  start() {
    if (this.raf || document.hidden) return;
    let last = 0;
    const loop = (now) => {
      this.raf = requestAnimationFrame(loop);
      const busy = this.state !== 'idle' || this.level > 0.02;
      const fps = this.reduced.matches ? 12 : busy ? 60 : 20; // idle orb stays under ~2 % CPU
      if (now - last < 1000 / fps - 2) return;
      const dt = Math.min(0.1, (now - last) / 1000); last = now;
      this.t += this.reduced.matches ? 0 : dt;
      this.readMic();
      this.level += (this.target - this.level) * 0.25;
      const k = this.reduced.matches ? 0.12 : 0.15;
      this.col = this.col.map((c, i) => c + (this.colTo[i] - c) * k);
      this.draw();
    };
    this.raf = requestAnimationFrame(loop);
  }
  stop() { cancelAnimationFrame(this.raf); this.raf = null; }

  blobs() {
    const S = this.S, c = S / 2, t = this.t, lv = this.level;
    const st = this.state; const amp = (st === 'thinking' ? 0.07 : st === 'listening' || st === 'speaking' ? 0.05 + lv * 0.08 : st === 'waiting' ? 0.05 : 0.035) * S;
    const sp = st === 'thinking' ? 2.2 : st === 'waiting' ? 1.6 : 1;
    const r = S * (0.15 + lv * 0.035);
    const b = [];
    for (let i = 0; i < 4; i++) {
      const a = t * sp * (0.7 + i * 0.23) + (i * Math.PI) / 2;
      b.push([c + Math.cos(a) * amp * (1 + 0.4 * Math.sin(t * 1.3 + i)), c + Math.sin(a * 1.1) * amp, r * (1 + 0.08 * Math.sin(t * 2.1 + i * 1.7))]);
    }
    for (let i = 0; i < this.sats; i++) {
      const a = t * 0.9 + (i * 2 * Math.PI) / this.sats; const d = S * 0.36;
      b.push([c + Math.cos(a) * d, c + Math.sin(a) * d, S * 0.052]);
    }
    return b;
  }
  draw() {
    const S = this.S, F = this.field, D = this.img.data, bl = this.blobs(), n = bl.length;
    for (let y = 0; y < S; y++) {
      for (let x = 0; x < S; x++) {
        let f = 0;
        for (let i = 0; i < n; i++) { const dx = x - bl[i][0], dy = y - bl[i][1]; f += (bl[i][2] * bl[i][2]) / (dx * dx + dy * dy + 1); }
        F[y * S + x] = f;
      }
    }
    const so = Math.round(S * 0.045), [cr, cg, cb] = this.col, [lr, lg, lb] = this.line;
    const hx = S * 0.38, hy = S * 0.34, hr = S * 0.075;
    for (let y = 0; y < S; y++) {
      for (let x = 0; x < S; x++) {
        const p = y * S + x, o = p * 4, f = F[p];
        let r = 0, g = 0, b = 0, a = 0;
        if (f >= 1.0) {
          const sh = Math.min(1, Math.max(0, (f - 1) * 0.9)); const k = 0.82 + 0.18 * sh; // deeper toward the rim
          r = cr * k; g = cg * k; b = cb * k; a = 255;
          const dx = x - hx, dy = y - hy; const d2 = (dx * dx) / 1.6 + dy * dy;
          if (d2 < hr * hr) { const w = 0.75 * (1 - Math.sqrt(d2) / hr); r += (255 - r) * w; g += (255 - g) * w; b += (255 - b) * w; }
        } else if (f >= 0.8) { r = lr; g = lg; b = lb; a = 255 * Math.min(1, (f - 0.8) / 0.04); }
        else {
          const sx = x - so, sy = y - so;
          if (sx >= 0 && sy >= 0 && F[sy * S + sx] >= 0.8) { r = lr; g = lg; b = lb; a = 190 * Math.min(1, (F[sy * S + sx] - 0.8) / 0.04); }
        }
        D[o] = r; D[o + 1] = g; D[o + 2] = b; D[o + 3] = a;
      }
    }
    this.ctx.putImageData(this.img, 0, 0);
  }

  /* ---------- mic + speech ---------- */
  bindInput() {
    const cv = this.cv;
    cv.addEventListener('pointerdown', (e) => { e.preventDefault(); cv.setPointerCapture?.(e.pointerId); this.talk(true); });
    const up = () => this.talk(false);
    cv.addEventListener('pointerup', up); cv.addEventListener('pointercancel', up);
    cv.addEventListener('keydown', (e) => { if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) { e.preventDefault(); this.talk(true); } });
    cv.addEventListener('keyup', (e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); this.talk(false); } });
  }
  toggle() { this.talk(!this.talking); }
  async talk(on) {
    if (on === this.talking) return; this.talking = on;
    if (on) {
      this.setState('listening');
      if (!this.noted) {
        this.noted = true;
        const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
        this.onNote(SR ? 'Speech-to-text uses your browser. In Chrome the audio is processed on Google’s servers.' : 'This browser has no speech-to-text; the orb still reacts to your voice.');
      }
      this.startMic(); this.startSpeech();
    } else {
      this.stopMic(); this.stopSpeech(); this.target = 0; this.setState(this.base);
    }
  }
  async startMic() {
    if (!navigator.mediaDevices?.getUserMedia) return;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      if (!this.talking) { this.stopMic(); return; }
      this.ac = this.ac || new (window.AudioContext || window.webkitAudioContext)();
      if (this.ac.state === 'suspended') await this.ac.resume();
      this.an = this.ac.createAnalyser(); this.an.fftSize = 512; this.buf = new Uint8Array(this.an.fftSize);
      this.src = this.ac.createMediaStreamSource(this.stream); this.src.connect(this.an);
    } catch (e) { this.onNote('Microphone blocked — allow it in the browser to talk.'); }
  }
  stopMic() {
    try { this.src && this.src.disconnect(); } catch { /* already gone */ }
    this.src = null; this.an = null;
    if (this.stream) { this.stream.getTracks().forEach((t) => t.stop()); this.stream = null; }
  }
  readMic() {
    if (!this.an) return;
    this.an.getByteTimeDomainData(this.buf); let s = 0;
    for (let i = 0; i < this.buf.length; i++) { const v = (this.buf[i] - 128) / 128; s += v * v; }
    this.target = Math.min(1, Math.sqrt(s / this.buf.length) * 5);
  }
  startSpeech() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition; if (!SR) return;
    try {
      const r = new SR(); r.continuous = true; r.interimResults = true; r.lang = navigator.language || 'en-US';
      let final = '';
      r.onresult = (e) => {
        let interim = '';
        for (let i = e.resultIndex; i < e.results.length; i++) { const t = e.results[i][0].transcript; if (e.results[i].isFinal) final += t; else interim += t; }
        this.onTranscript((final + interim).trim(), false);
        this.onChunk(final.trim(), interim.trim()); // listen mode: lets Home stop on the first final result
      };
      r.onend = () => { if (final.trim()) this.onTranscript(final.trim(), true); this.rec = null; };
      r.onerror = (e) => { if (e.error === 'not-allowed') this.onNote('Speech recognition was blocked.'); };
      r.start(); this.rec = r;
    } catch { /* recognition busy */ }
  }
  stopSpeech() { try { this.rec && this.rec.stop(); } catch { /* stopped */ } }

  /* ---------- read-aloud ---------- */
  speak(text) {
    if (!this.say || !window.speechSynthesis || !text) return;
    const h = speakLong(text, {   // whole reply, chunked: no 1,500-char cut, no Chrome 15 s cut-off
      onstart: () => { if (this.reading !== h) return; this.speaking = true; this.setState('speaking'); },
      onboundary: () => { this.target = 0.6; setTimeout(() => { this.target = 0.1; }, 120); },
      onend: () => { if (this.reading !== h) return; this.speaking = false; this.target = 0; this.setState(this.base); this.reading = null; },
    });
    this.reading = h;
  }
  stopReading() { if (this.reading) this.reading.cancel(); else stopSpeaking(); }
  setSay(on) { this.say = on; if (!on) this.stopReading(); }
}
