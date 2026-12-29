// Prefer an installed English male browser voice for optional read-aloud.
const MALE_NAME = /(?:^|[^a-z])(male|john|joe|david|daniel|alex|guy|george|fred|arthur|thomas|ryan)(?:[^a-z]|$)/i;

export function maleUtterance(text) {
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.pitch = 0.68;
  utterance.rate = 1.16;
  const voices = window.speechSynthesis?.getVoices?.() || [];
  const male = voices.find((v) => /^en(?:[-_]|$)/i.test(v.lang || '') && MALE_NAME.test(v.name || '') && !/female/i.test(v.name || ''));
  if (male) { utterance.voice = male; utterance.lang = male.lang; }
  else utterance.lang = 'en-US';
  return utterance;
}

/* Clean markdown for the ear: code blocks become "code block", tables/markup characters are dropped, links keep text. */
export function speakable(text) {
  return String(text || '')
    .replace(/```[\s\S]*?```/g, ' code block. ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/^\s*\|?[\s:|-]+\|[\s:|-]*$/gm, ' ')      // table separator rows
    .replace(/^\s{0,3}#{1,6}\s+(.*)$/gm, '$1.')         // headings end a sentence
    .replace(/^\s*[-*+]\s+/gm, '')                       // bullets
    .replace(/[*_>|#~]/g, ' ')
    .replace(/[ \t]+/g, ' ')
    .trim();
}

/* Chrome stops a single utterance after ~15 s and long texts used to be cut at 1,500 chars, so long replies broke off
   after 3-4 paragraphs. Split into sentence-sized pieces (≤ max chars) and queue them all. */
export function chunks(text, max = 220) {
  const out = [];
  const paras = speakable(text).split(/\n{1,}/).map((p) => p.trim()).filter(Boolean);
  for (const para of paras) {
    const sentences = para.match(/[^.!?;:]+[.!?;:]+["')\]]*\s*|[^.!?;:]+$/g) || [para];
    let cur = '';
    for (let s of sentences) {
      s = s.trim(); if (!s) continue;
      while (s.length > max) { // a very long sentence: break at a comma or space
        let cut = s.lastIndexOf(', ', max); if (cut < max / 2) cut = s.lastIndexOf(' ', max); if (cut < max / 2) cut = max;
        if (cur) { out.push(cur); cur = ''; }
        out.push(s.slice(0, cut + 1).trim()); s = s.slice(cut + 1).trim();
      }
      if ((cur + ' ' + s).trim().length > max) { if (cur) out.push(cur); cur = s; } else cur = (cur + ' ' + s).trim();
    }
    if (cur) out.push(cur);
  }
  return out;
}

let gen = 0;
/* Speak the WHOLE text. Returns a handle {cancel()}; hooks: onstart (first piece), onend (all done or cancelled),
   onboundary (word boundary, for the orb). A newer speakLong() or stopSpeaking() cancels the older one. */
export function speakLong(text, { onstart, onend, onboundary, onpiece } = {}) {
  const synth = window.speechSynthesis;
  const pieces = chunks(text);
  if (!synth || !pieces.length) { onend && onend(); return { cancel() {}, pieces: 0 }; }
  const my = ++gen; let started = false; let done = false;
  synth.cancel();
  const finish = () => { if (done) return; done = true; clearInterval(keep); onend && onend(); };
  // Chrome on Linux can stall the queue silently; a pause/resume nudge keeps it moving while we are speaking
  const keep = setInterval(() => { if (my !== gen) { clearInterval(keep); return; } if (synth.speaking && !synth.paused) { synth.pause(); synth.resume(); } }, 10000);
  pieces.forEach((p, i) => {
    const u = maleUtterance(p);
    u.onstart = () => { if (my !== gen) return; if (!started) { started = true; onstart && onstart(); } onpiece && onpiece(i, pieces.length); };
    if (onboundary) u.onboundary = () => { if (my === gen) onboundary(); };
    u.onend = () => { if (my === gen && i === pieces.length - 1) finish(); };
    u.onerror = (e) => { if (my !== gen || (e && (e.error === 'interrupted' || e.error === 'canceled'))) { if (my !== gen) finish(); return; } if (i === pieces.length - 1) finish(); };
    synth.speak(u);
  });
  return { pieces: pieces.length, cancel() { if (my === gen) { gen++; synth.cancel(); } finish(); } };
}
export function stopSpeaking() { gen++; try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (e) { /* no voice */ } }
