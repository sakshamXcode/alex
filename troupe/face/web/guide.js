import { api } from './api.js';
import { speakLong } from './speech.js';

const $ = (id) => document.getElementById(id);
const node = (tag, cls, content) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (content !== undefined) el.textContent = content;
  return el;
};
let doc = null;
let knowledge = [];
let selected = '';
let selectedPath = '';
let currentSource = '';
let speakingBrowser = false;

function banner(message) {
  const el = $('banner'); el.textContent = message; el.hidden = !message;
  if (message) setTimeout(() => { if (el.textContent === message) el.hidden = true; }, 6500);
}
function status(message) { $('ask-status').textContent = message || ''; }

async function speak(text) {
  const plain = String(text || '').replace(/```[\s\S]*?```/g, ' code block ').replace(/[#*_`>|]/g, ' ').trim().slice(0, 4400);
  if (!plain) return;
  try {
    await api('/api/guide/speak', { method: 'POST', body: { text: plain } });
    $('speech-controls').hidden = false;
    speakingBrowser = false;
  } catch (e) {
    if (!window.speechSynthesis) { banner(e.message); return; }
    speakLong(String(text || ''), { onend: () => { $('speech-controls').hidden = true; speakingBrowser = false; } });
    speakingBrowser = true;
    $('speech-controls').hidden = false;
    banner('Local voice unavailable; using this browser’s voice.');
  }
}
async function stopSpeech() {
  if (speakingBrowser) window.speechSynthesis?.cancel();
  try { await api('/api/guide/speak/stop', { method: 'POST', body: {} }); } catch { /* browser fallback is already stopped */ }
  $('speech-controls').hidden = true;
  speakingBrowser = false;
}

function filePill(path) {
  const btn = node('button', '', path);
  btn.type = 'button'; btn.title = `Open ${path}`;
  btn.addEventListener('click', () => openSource(path));
  return btn;
}
function pills(paths, parent) {
  const wrap = node('div', 'file-pills');
  for (const path of paths || []) wrap.append(filePill(path));
  parent.append(wrap);
}

function renderNav() {
  const nav = $('toc-links'); nav.replaceChildren();
  const links = [['start', 'Overview'], ['stack-panel', 'Tech stack'], ['flows-panel', 'Action flows'],
    ['lessons-panel', 'Deep lessons'], ['files-panel', 'File atlas'], ['faq-panel', 'Q&A'],
    ['source-panel', 'Source viewer']];
  for (const [id, label] of links) {
    const a = node('a', '', label); a.href = `#${id}`; nav.append(a);
  }
}
function renderStack() {
  const host = $('stack-list'); host.replaceChildren();
  for (const item of doc.stack) host.append(node('article', '', item));
}
function renderFlow(index = 0) {
  const tabs = $('flow-tabs'); tabs.replaceChildren();
  doc.flows.forEach((flow, i) => {
    const btn = node('button', '', flow.title); btn.type = 'button'; btn.setAttribute('role', 'tab');
    btn.setAttribute('aria-selected', String(index === i)); btn.addEventListener('click', () => renderFlow(i)); tabs.append(btn);
  });
  const flow = doc.flows[index];
  const view = $('flow-view'); view.replaceChildren(node('h3', '', flow.title));
  const track = node('div', 'flow-track');
  flow.steps.forEach(([name, detail], i) => {
    if (i) track.append(node('span', 'flow-arrow', '→'));
    const card = node('article', 'flow-node'); card.append(node('strong', '', `${i + 1}. ${name}`), node('p', '', detail)); track.append(card);
  });
  view.append(track);
}
function renderLessons() {
  const host = $('lessons'); host.replaceChildren();
  for (const lesson of doc.sections) {
    const section = node('article', 'lesson'); section.id = `lesson-${lesson.id}`;
    section.append(node('h3', '', lesson.title), node('p', 'summary', lesson.summary));
    for (const paragraph of lesson.paragraphs) section.append(node('p', '', paragraph));
    pills(lesson.files, section);
    const actions = node('div', 'lesson-actions');
    const hear = node('button', 'text-button', '▶ Hear this lesson'); hear.type = 'button';
    hear.addEventListener('click', () => speak([lesson.title, lesson.summary, ...lesson.paragraphs].join(' ')));
    const ask = node('button', 'text-button', 'Ask about this'); ask.type = 'button';
    ask.addEventListener('click', () => { $('question').value = `Explain ${lesson.title.toLowerCase()} step by step`; $('question').focus(); });
    actions.append(hear, ask); section.append(actions); host.append(section);
  }
}
function renderFiles(query = '') {
  const host = $('file-groups'); host.replaceChildren();
  const q = query.toLowerCase().trim();
  const entries = doc.files.filter((f) => !q || `${f.path} ${f.role} ${f.flow} ${f.group}`.toLowerCase().includes(q));
  $('file-count').textContent = `${entries.length} of ${doc.files.length} files`;
  const groups = new Map();
  for (const f of entries) {
    if (!groups.has(f.group)) groups.set(f.group, []);
    groups.get(f.group).push(f);
  }
  for (const [group, files] of groups) {
    const box = node('section', 'file-group'); box.append(node('h3', '', group));
    for (const f of files) {
      const card = node('article', 'file-card');
      const button = node('button', '', f.path); button.type = 'button'; button.addEventListener('click', () => openSource(f.path));
      const detail = node('div'); detail.append(node('p', '', f.role), node('small', '', `Action / caller: ${f.flow}`));
      card.append(button, detail); box.append(card);
    }
    host.append(box);
  }
  if (!entries.length) host.append(node('p', '', 'No source file matches that search.'));
}
function renderFaq() {
  const host = $('faq'); host.replaceChildren();
  for (const item of doc.faq) {
    const card = node('article', 'faq-item'); card.append(node('h3', '', item.question), node('p', '', item.answer));
    pills(item.files, card); host.append(card);
  }
}
async function openSource(path) {
  try {
    const result = await api(`/api/guide/source?path=${encodeURIComponent(path)}`);
    currentSource = path;
    $('source-title').textContent = path;
    const lines = result.text.split('\n');
    const width = String(lines.length).length;
    $('source-code').textContent = lines.map((line, i) => `${String(i + 1).padStart(width)}  ${line}`).join('\n');
    $('source-hint').textContent = `${lines.length} lines · select code here and ask a question. This is the actual source file.`;
    $('source-speak').hidden = false;
    $('source-panel').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) { banner(e.message); }
}
function setSelection(text, path = '') {
  selected = String(text || '').trim().slice(0, 1500);
  selectedPath = selected ? path : '';
  $('selection-box').hidden = !selected;
  $('selection-box').querySelector('strong').textContent = path ? `Selected from ${path}` : 'Selected text';
  $('selection-text').textContent = selected;
  $('selection-action').hidden = !selected;
}
function captureSelection() {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed) return;
  const anchor = selection.anchorNode?.parentElement;
  if (!anchor || (!anchor.closest('#guide-main') && !anchor.closest('#knowledge'))) return;
  const text = selection.toString().trim();
  if (text.length >= 3) setSelection(text, anchor.closest('#source-code') ? currentSource : '');
}
function renderKnowledge() {
  const host = $('knowledge'); host.replaceChildren();
  $('knowledge-count').textContent = String(knowledge.length);
  if (!knowledge.length) { host.append(node('p', '', 'Questions you ask will appear here.')); return; }
  for (const item of knowledge) {
    const card = node('article', 'qa'); card.id = `qa-${item.id}`;
    card.append(node('h4', '', item.question), node('time', '', new Date(item.at).toLocaleString()));
    if (item.selection) card.append(node('blockquote', '', item.selection));
    card.append(node('span', 'answer-kind', 'LOCAL · SOURCE LINKED'), node('p', '', item.answer));
    pills(item.files, card);
    if (item.ai_answer) {
      card.append(node('span', 'answer-kind', 'CLAUDE · AI ASSISTED, VERIFY IN SOURCE'), node('p', '', item.ai_answer));
      if (item.ai_usage) {
        const u = item.ai_usage.usage || {};
        const n = Number(u.input_tokens || 0) + Number(u.output_tokens || 0);
        const cost = item.ai_usage.reported_cost_usd;
        card.append(node('small', '', `${n || 'Unmetered'} tokens · ${cost == null ? 'USD unreported' : `$${Number(cost).toFixed(4)} provider reported`}`));
      }
    }
    const actions = node('div', 'actions');
    const hear = node('button', '', '▶ Hear'); hear.type = 'button';
    hear.addEventListener('click', () => speak(item.ai_answer || item.answer)); actions.append(hear);
    if (!item.ai_answer && doc.capabilities.claude_available) {
      const ai = node('button', 'ai', 'Improve with Claude · one turn'); ai.type = 'button';
      ai.title = 'Explicit model call; at most the configured CLI per-turn budget. Nothing runs in the background.';
      ai.addEventListener('click', async () => {
        ai.disabled = true; ai.textContent = 'Asking Claude…';
        status('One bounded Claude answer is running. Local answer stays saved.');
        try {
          const updated = await api(`/api/guide/knowledge/${item.id}/ai`, { method: 'POST', body: {} });
          knowledge = knowledge.map((x) => x.id === item.id ? updated : x);
          renderKnowledge(); status('Claude answer saved next to the local explanation.');
        } catch (e) { ai.disabled = false; ai.textContent = 'Improve with Claude · one turn'; status(e.message); }
      }); actions.append(ai);
    }
    const del = node('button', 'danger', 'Remove'); del.type = 'button';
    del.addEventListener('click', async () => {
      try { await api(`/api/guide/knowledge/${item.id}/delete`, { method: 'POST', body: {} });
        knowledge = knowledge.filter((x) => x.id !== item.id); renderKnowledge(); status('Saved answer removed.');
      } catch (e) { status(e.message); }
    }); actions.append(del);
    card.append(actions); host.append(card);
  }
}

async function load() {
  try {
    [doc, knowledge] = await Promise.all([api('/api/guide'), api('/api/guide/knowledge')]);
    renderNav(); renderStack(); renderFlow(); renderLessons(); renderFiles(); renderFaq(); renderKnowledge();
  } catch (e) { banner(`Guide could not load: ${e.message}`); }
}
$('theme').addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('troupe.theme', next); } catch { /* no storage */ }
});
$('file-search').addEventListener('input', (e) => { if (doc) renderFiles(e.target.value); });
$('ask-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const q = $('question').value.trim();
  if (!q) { status('Write a question first.'); return; }
  const button = $('ask-form').querySelector('button[type=submit]'); button.disabled = true;
  status('Searching the local source guide…');
  try {
    const item = await api('/api/guide/ask', { method: 'POST', body: { question: q, selection: selected, source_path: selectedPath } });
    knowledge.unshift(item); renderKnowledge(); $('question').value = ''; setSelection('');
    $('qa-' + item.id)?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    status('Answer saved privately. No model tokens used.');
  } catch (err) { status(err.message); }
  finally { button.disabled = false; }
});
$('clear-selection').addEventListener('click', () => setSelection(''));
$('ask-selection').addEventListener('click', () => { $('selection-action').hidden = true; $('question').focus(); });
$('hear-selection').addEventListener('click', () => { $('selection-action').hidden = true; speak(selected); });
$('source-speak').addEventListener('click', () => speak(selected || `${currentSource}. ${$('source-hint').textContent}`));
$('stop-speech').addEventListener('click', stopSpeech);
document.addEventListener('mouseup', () => setTimeout(captureSelection, 0));
document.addEventListener('keyup', (e) => { if (e.key === 'Shift' || e.key.startsWith('Arrow')) captureSelection(); });
document.addEventListener('click', (e) => {
  if (e.target.matches('[data-speak-target]')) speak($(e.target.dataset.speakTarget)?.textContent || '');
});
load();
